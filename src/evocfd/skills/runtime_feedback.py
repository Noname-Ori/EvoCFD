from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.contracts import FailureSignature, MCPResult, ValidationFinding
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore

from .registry import SkillRegistry


@dataclass(frozen=True)
class RuntimeSkillFeedback:
    skill_id: str
    event_type: str
    outcome: str
    original_resolved: bool
    damage_detected: bool
    score_event: dict[str, object] | None = None
    validation_result: MCPResult | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


def record_repair_skill_runtime_feedback(
    *,
    registry: SkillRegistry,
    dispatcher: MCPDispatcher,
    skill_id: str,
    case_path: str | Path,
    original_signatures: list[FailureSignature],
    execution_status: str,
    execution_results: list[MCPResult],
    version: str = "baseline",
    trace_id: str | None = None,
    trace_store: TraceStore | None = None,
    baseline_validation: MCPResult | None = None,
    token_delta: int | None = None,
    defer_score: bool = False,
) -> RuntimeSkillFeedback:
    """Evaluate a repair skill after use and feed score/history evidence back to the registry."""

    feedback = evaluate_repair_skill_runtime_feedback(
        dispatcher=dispatcher,
        skill_id=skill_id,
        case_path=case_path,
        original_signatures=original_signatures,
        execution_status=execution_status,
        execution_results=execution_results,
        trace_id=trace_id,
        baseline_validation=baseline_validation,
    )
    score_event = None
    if not defer_score:
        try:
            score_event = registry.update_skill_score(
                skill_id,
                event_type=feedback.event_type,
                trace_id=trace_id,
                outcome=feedback.outcome,
                token_delta=token_delta,
                version=version,
            )
        except FileNotFoundError:
            score_event = None

    event_kind = "runtime_feedback_pending" if defer_score else "runtime_feedback"
    registry.append_skill_history(
        skill_id,
        {
            "type": event_kind,
            "trace_id": trace_id,
            "event_type": feedback.event_type,
            "outcome": feedback.outcome,
            "original_resolved": feedback.original_resolved,
            "damage_detected": feedback.damage_detected,
            "diagnostics": feedback.diagnostics,
        },
        version=version,
    )
    if trace_id and trace_store:
        trace_store.append_skill_event(
            trace_id,
            {
                "type": event_kind,
                "skill_id": skill_id,
                "event_type": feedback.event_type,
                "outcome": feedback.outcome,
                "original_resolved": feedback.original_resolved,
                "damage_detected": feedback.damage_detected,
                "diagnostics": feedback.diagnostics,
                "score_deferred": defer_score,
                "score_delta": score_event.get("score_delta") if score_event else None,
                "score_after": score_event.get("score_after") if score_event else None,
            },
        )
    return RuntimeSkillFeedback(
        skill_id=feedback.skill_id,
        event_type=feedback.event_type,
        outcome=feedback.outcome,
        original_resolved=feedback.original_resolved,
        damage_detected=feedback.damage_detected,
        score_event=score_event,
        validation_result=feedback.validation_result,
        diagnostics=feedback.diagnostics,
    )


def finalize_deferred_repair_skill_feedback(
    *,
    registry: SkillRegistry,
    trace_store: TraceStore,
    trace_id: str,
    workflow_status: str,
    version: str = "baseline",
    token_delta: int | None = None,
) -> list[dict[str, object]]:
    """Settle pending repair-skill feedback once the workflow outcome is known."""

    trace = trace_store.load(trace_id)
    finalized_keys = {
        (event.get("skill_id"), event.get("pending_index"))
        for event in trace.skill_events
        if event.get("type") == "runtime_feedback_finalized"
    }
    pending_events = []
    for pending_index, event in enumerate(
        item for item in trace.skill_events if item.get("type") == "runtime_feedback_pending"
    ):
        if (event.get("skill_id"), pending_index) in finalized_keys:
            continue
        pending_events.append((pending_index, event))
    settled: list[dict[str, object]] = []
    latest_pending_index = max((index for index, _event in pending_events), default=-1)
    for index, event in pending_events:
        skill_id = str(event.get("skill_id") or "")
        if not skill_id:
            continue
        final_event_type, final_outcome = _final_repair_feedback_event(
            pending_event=event,
            workflow_status=workflow_status,
            later_repair_observed=index < latest_pending_index,
        )
        score_event = None
        if final_event_type != "neutral":
            try:
                score_event = registry.update_skill_score(
                    skill_id,
                    event_type=final_event_type,
                    trace_id=trace_id,
                    outcome=final_outcome,
                    token_delta=token_delta,
                    version=version,
                )
            except FileNotFoundError:
                score_event = None
        settlement = {
            "type": "runtime_feedback_finalized",
            "skill_id": skill_id,
            "trace_id": trace_id,
            "pending_index": index,
            "workflow_status": workflow_status,
            "pending_event_type": event.get("event_type"),
            "pending_outcome": event.get("outcome"),
            "event_type": final_event_type,
            "outcome": final_outcome,
            "original_resolved": bool(event.get("original_resolved")),
            "damage_detected": bool(event.get("damage_detected")),
            "later_repair_observed": index < latest_pending_index,
            "score_delta": score_event.get("score_delta") if score_event else None,
            "score_after": score_event.get("score_after") if score_event else None,
        }
        registry.append_skill_history(skill_id, settlement, version=version)
        trace_store.append_skill_event(trace_id, settlement)
        settled.append(settlement)
    return settled


def _final_repair_feedback_event(
    *,
    pending_event: dict[str, Any],
    workflow_status: str,
    later_repair_observed: bool = False,
) -> tuple[str, str]:
    if bool(pending_event.get("damage_detected")):
        return "failure_with_damage", "failed_with_damage"
    if workflow_status == "success":
        if pending_event.get("event_type") != "success" or not bool(pending_event.get("original_resolved")):
            return "neutral", "workflow_success_after_other_repair"
        if later_repair_observed:
            return "neutral", "workflow_success_after_later_repair"
        return "success", "workflow_success"
    if workflow_status == "progressing_timeout":
        return "neutral", "workflow_progressing_timeout_indeterminate"
    if bool(pending_event.get("original_resolved")) and not bool(pending_event.get("damage_detected")):
        return "neutral", "workflow_failed_after_original_repair_resolved"
    return "failure_unresolved", "workflow_failed_after_repair"


def record_setup_skill_runtime_feedback(
    *,
    registry: SkillRegistry,
    dispatcher: MCPDispatcher,
    skill_id: str,
    case_path: str | Path,
    execution_status: str,
    execution_results: list[MCPResult],
    version: str = "baseline",
    trace_id: str | None = None,
    trace_store: TraceStore | None = None,
    baseline_validation: MCPResult | None = None,
    token_delta: int | None = None,
) -> RuntimeSkillFeedback:
    """Evaluate a setup skill after use and feed score/history evidence back to the registry."""

    feedback = evaluate_setup_skill_runtime_feedback(
        dispatcher=dispatcher,
        skill_id=skill_id,
        case_path=case_path,
        execution_status=execution_status,
        execution_results=execution_results,
        trace_id=trace_id,
        baseline_validation=baseline_validation,
    )
    try:
        score_event = registry.update_skill_score(
            skill_id,
            event_type=feedback.event_type,
            trace_id=trace_id,
            outcome=feedback.outcome,
            token_delta=token_delta,
            version=version,
        )
    except FileNotFoundError:
        score_event = None

    registry.append_skill_history(
        skill_id,
        {
            "type": "runtime_feedback",
            "trace_id": trace_id,
            "event_type": feedback.event_type,
            "outcome": feedback.outcome,
            "original_resolved": feedback.original_resolved,
            "damage_detected": feedback.damage_detected,
            "diagnostics": feedback.diagnostics,
        },
        version=version,
    )
    if trace_id and trace_store:
        trace_store.append_skill_event(
            trace_id,
            {
                "type": "runtime_feedback",
                "skill_id": skill_id,
                "event_type": feedback.event_type,
                "outcome": feedback.outcome,
                "original_resolved": feedback.original_resolved,
                "damage_detected": feedback.damage_detected,
                "diagnostics": feedback.diagnostics,
                "score_delta": score_event.get("score_delta") if score_event else None,
                "score_after": score_event.get("score_after") if score_event else None,
            },
        )
    return RuntimeSkillFeedback(
        skill_id=feedback.skill_id,
        event_type=feedback.event_type,
        outcome=feedback.outcome,
        original_resolved=feedback.original_resolved,
        damage_detected=feedback.damage_detected,
        score_event=score_event,
        validation_result=feedback.validation_result,
        diagnostics=feedback.diagnostics,
    )


def evaluate_repair_skill_runtime_feedback(
    *,
    dispatcher: MCPDispatcher,
    skill_id: str,
    case_path: str | Path,
    original_signatures: list[FailureSignature],
    execution_status: str,
    execution_results: list[MCPResult],
    trace_id: str | None = None,
    baseline_validation: MCPResult | None = None,
) -> RuntimeSkillFeedback:
    validation = _latest_validation_result(execution_results)
    validation_generated = False
    if validation is None:
        validation = dispatcher.dispatch(
            "validate_case_static",
            {"case_path": str(case_path)},
            trace_id=trace_id,
            action_id=f"{skill_id}:runtime-feedback:validate",
        )
        validation_generated = True

    before_fatal = _fatal_finding_keys(baseline_validation)
    after_fatal = _fatal_finding_keys(validation)
    new_fatal = sorted(after_fatal - before_fatal)
    unrelated_new_fatal = [
        item
        for item in new_fatal
        if not _finding_key_matches_original_signatures(item, original_signatures)
    ]

    damage_detected = bool(unrelated_new_fatal)
    validation_success = validation.status == "success"
    tool_failures = [item for item in execution_results if item.status != "success"]
    original_resolved = execution_status == "success" and validation_success and not tool_failures

    diagnostics: list[dict[str, Any]] = []
    if validation_generated:
        diagnostics.append(
            {
                "type": "runtime_validation_added",
                "message": "validate_case_static was added because the skill plan did not include a validation result.",
            }
        )
    if tool_failures:
        diagnostics.append(
            {
                "type": "skill_tool_failure",
                "failed_tools": [item.tool_name for item in tool_failures],
                "diagnostics": [diagnostic for item in tool_failures for diagnostic in item.diagnostics],
            }
        )
    if damage_detected:
        diagnostics.append(
            {
                "type": "runtime_damage_detected",
                "message": "repair skill introduced new fatal static validation findings.",
                "new_fatal_findings": unrelated_new_fatal,
            }
        )
    elif not original_resolved:
        diagnostics.append(
            {
                "type": "runtime_repair_unresolved",
                "message": "repair skill did not produce a validated repaired case, but no new fatal static damage was detected.",
                "validation_status": validation.status,
                "remaining_fatal_findings": sorted(after_fatal),
            }
        )

    if damage_detected:
        event_type = "failure_with_damage"
        outcome = "failed_with_damage"
    elif original_resolved:
        event_type = "success"
        outcome = "success"
    else:
        event_type = "failure_unresolved"
        outcome = "failed_unresolved"

    return RuntimeSkillFeedback(
        skill_id=skill_id,
        event_type=event_type,
        outcome=outcome,
        original_resolved=original_resolved,
        damage_detected=damage_detected,
        validation_result=validation,
        diagnostics=diagnostics,
    )


def evaluate_setup_skill_runtime_feedback(
    *,
    dispatcher: MCPDispatcher,
    skill_id: str,
    case_path: str | Path,
    execution_status: str,
    execution_results: list[MCPResult],
    trace_id: str | None = None,
    baseline_validation: MCPResult | None = None,
) -> RuntimeSkillFeedback:
    validation = _latest_validation_result(execution_results)
    validation_generated = False
    if validation is None:
        validation = dispatcher.dispatch(
            "validate_case_static",
            {"case_path": str(case_path)},
            trace_id=trace_id,
            action_id=f"{skill_id}:setup-runtime-feedback:validate",
        )
        validation_generated = True

    before_fatal = _fatal_finding_keys(baseline_validation)
    after_fatal = _fatal_finding_keys(validation)
    new_fatal = sorted(after_fatal - before_fatal)
    damage_detected = bool(new_fatal)
    validation_success = validation.status == "success"
    tool_failures = [item for item in execution_results if item.status != "success"]
    original_resolved = execution_status == "success" and validation_success and not damage_detected

    diagnostics: list[dict[str, Any]] = []
    if validation_generated:
        diagnostics.append(
            {
                "type": "runtime_validation_added",
                "message": "validate_case_static was added because the setup skill plan did not include a validation result.",
            }
        )
    if tool_failures:
        diagnostics.append(
            {
                "type": "skill_tool_failure" if not original_resolved else "skill_tool_nonblocking_failure",
                "failed_tools": [item.tool_name for item in tool_failures],
                "diagnostics": [diagnostic for item in tool_failures for diagnostic in item.diagnostics],
            }
        )
    if damage_detected:
        diagnostics.append(
            {
                "type": "runtime_damage_detected",
                "message": "setup skill introduced new fatal static validation findings.",
                "new_fatal_findings": new_fatal,
            }
        )
    elif not original_resolved:
        diagnostics.append(
            {
                "type": "runtime_setup_unresolved",
                "message": "setup skill did not produce a statically valid case, but no new fatal static damage was detected.",
                "validation_status": validation.status,
                "remaining_fatal_findings": sorted(after_fatal),
            }
        )

    if damage_detected:
        event_type = "failure_with_damage"
        outcome = "failed_with_damage"
    elif original_resolved:
        event_type = "success"
        outcome = "success"
    else:
        event_type = "failure_unresolved"
        outcome = "failed_unresolved"

    return RuntimeSkillFeedback(
        skill_id=skill_id,
        event_type=event_type,
        outcome=outcome,
        original_resolved=original_resolved,
        damage_detected=damage_detected,
        validation_result=validation,
        diagnostics=diagnostics,
    )


def _latest_validation_result(results: list[MCPResult]) -> MCPResult | None:
    for result in reversed(results):
        if result.tool_name == "validate_case_static":
            return result
    return None


def _fatal_finding_keys(result: MCPResult | None) -> set[str]:
    if result is None:
        return set()
    keys: set[str] = set()
    for item in result.artifacts.get("findings", []) or []:
        finding = ValidationFinding.model_validate(item)
        if finding.severity == "fatal":
            keys.add(_finding_key(finding))
    for item in result.diagnostics:
        try:
            finding = ValidationFinding.model_validate(item)
        except Exception:
            continue
        if finding.severity == "fatal":
            keys.add(_finding_key(finding))
    return keys


def _finding_key(finding: ValidationFinding) -> str:
    evidence = finding.evidence or {}
    evidence_key = ""
    if evidence.get("missing_patches"):
        evidence_key = "missing:" + ",".join(sorted(str(item) for item in evidence["missing_patches"]))
    if evidence.get("extra_patches"):
        evidence_key = "extra:" + ",".join(sorted(str(item) for item in evidence["extra_patches"]))
    return "|".join(
        [
            finding.type,
            (finding.file or "").replace("\\", "/"),
            finding.location or "",
            evidence_key,
        ]
    )


def _finding_key_matches_original_signatures(key: str, signatures: list[FailureSignature]) -> bool:
    finding_type, finding_file, *_ = key.split("|")
    for signature in signatures:
        if finding_type == signature.error_type:
            return True
        for mentioned in signature.mentioned_files:
            normalized = _normalize_case_relative_file(mentioned)
            if normalized and normalized == finding_file:
                return True
    return False


def _normalize_case_relative_file(value: str) -> str | None:
    normalized = str(value).replace("\\", "/").strip()
    for marker in ("system/", "constant/", "0/"):
        index = normalized.find(marker)
        if index >= 0:
            parts = normalized[index:].split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else normalized[index:]
    return normalized if normalized else None
