from __future__ import annotations

import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

from evocfd.contracts import MCPResult, SkillProposal, WorkflowTrace
from evocfd.contracts.models import utc_now
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore

from .candidate_maintenance import best_skill_match, maintain_guidance_candidates, merge_candidate_into_active
from .evolution_agent import JsonChatClient, SkillEvolutionAgent
from .learning import propose_repair_skill_from_segment, propose_setup_skill_from_segment
from .quality_gate import CandidateQualityIssue, evaluate_candidate_quality, has_blocking_quality_issue, quality_issues_to_diagnostics
from .records import append_history_event, read_skill_record, record_to_skill, write_skill_record
from .registry import SkillRegistry
from .segmentation import TraceSegment, segment_repair_trace, segment_setup_trace
from .taxonomy import classify_object_from_keys, classify_object_from_segment
from .text_hygiene import skill_markdown_hygiene_issues

MAX_EVOLUTION_SEGMENTS = 4
MAX_QUALITY_FEEDBACK_REVISIONS = 2
from .verification import CandidateReplayResult, verify_candidate_by_replay


@dataclass(frozen=True)
class CandidateEvolutionRecord:
    proposal_id: str
    source_trace_id: str
    segment_id: str | None = None
    skill_id: str | None = None
    candidate_path: str | None = None
    review_status: str = "not_verified"
    promoted: bool = False
    rejected: bool = False
    replay: CandidateReplayResult | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class SkillMaintenanceRecord:
    skill_id: str
    action: str
    score: int | None = None
    threshold: int | None = None
    path: str | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class SkillEvolutionResult:
    trace_id: str
    candidate_records: list[CandidateEvolutionRecord] = field(default_factory=list)
    maintenance_records: list[SkillMaintenanceRecord] = field(default_factory=list)


def run_skill_evolution_from_trace(
    trace: WorkflowTrace,
    *,
    registry: SkillRegistry,
    dispatcher: MCPDispatcher | None = None,
    trace_store: TraceStore | None = None,
    case_path: str | Path | None = None,
    version: str = "baseline",
    skill_types: Iterable[str] = ("repair", "setup"),
    skill_evolution_client: JsonChatClient | None = None,
    allow_rule_fallback: bool = True,
    auto_promote: bool = True,
    reject_failed: bool = True,
    enforce_thresholds: bool = True,
    max_quality_feedback_revisions: int = MAX_QUALITY_FEEDBACK_REVISIONS,
) -> SkillEvolutionResult:
    """Create, verify, and optionally promote candidate skills from a trace."""

    selected_types = set(skill_types)
    segments = []
    if "repair" in selected_types:
        segments.extend(segment_repair_trace(trace))
    if "setup" in selected_types:
        segments.extend(segment_setup_trace(trace))
    selected_segments, skipped_segments = _select_evolution_segments(segments)

    records: list[CandidateEvolutionRecord] = []
    if not selected_segments:
        records.append(
            CandidateEvolutionRecord(
                proposal_id=f"no-segment:{trace.trace_id}",
                source_trace_id=trace.trace_id,
                review_status="no_segment",
                diagnostics=[
                    {
                        "type": "skill_evolution_no_segment",
                        "message": "no successful setup/repair segment was available for the requested skill types",
                        "requested_skill_types": sorted(selected_types),
                    }
                ],
            )
        )
    for segment in skipped_segments:
        records.append(
            CandidateEvolutionRecord(
                proposal_id=f"skipped-by-budget:{segment.segment_id}",
                source_trace_id=trace.trace_id,
                segment_id=segment.segment_id,
                review_status="skipped_by_segment_budget",
                diagnostics=[
                    {
                        "type": "skill_evolution_segment_budget",
                        "message": "segment skipped because the trace exceeded the bounded skill-evolution segment budget",
                        "max_segments": MAX_EVOLUTION_SEGMENTS,
                        "segment_type": segment.segment_type,
                    }
                ],
            )
        )
    for segment in selected_segments:
        segment_object = classify_object_from_segment(segment)
        proposal, proposal_diagnostics = _proposal_from_segment(
            trace,
            segment,
            client=skill_evolution_client,
            allow_rule_fallback=allow_rule_fallback,
        )
        if proposal is None:
            records.append(
                CandidateEvolutionRecord(
                    proposal_id=f"no-proposal:{segment.segment_id}",
                    source_trace_id=trace.trace_id,
                    segment_id=segment.segment_id,
                    review_status="no_candidate",
                    diagnostics=[
                        *proposal_diagnostics,
                        {
                            "type": "skill_evolution_no_candidate",
                            "stage": segment.segment_type,
                            "object": segment_object,
                            "agent_called": skill_evolution_client is not None,
                            "rule_fallback_allowed": allow_rule_fallback,
                            "segment_has_reusable_action": any(
                                action.tool_name
                                in {
                                    "write_openfoam_file",
                                    "patch_dictionary_entry",
                                    "patch_dictionary_block",
                                    "patch_boundary_field",
                                    "remove_boundary_patch_entry",
                                    "reconcile_boundary_fields",
                                    "create_field_file",
                                    "set_internal_field_from_boundary_value",
                                    "set_simple_numerical_stabilization",
                                    "set_field_relaxation_factors",
                                    "raise_field_relaxation_factors",
                                    "set_limit_velocity_startup_guard",
                                    "set_limited_nonorthogonal_schemes",
                                    "set_transport_solver_fallback",
                                }
                                for action in segment.actions
                            ),
                        },
                    ],
                )
            )
            continue
        proposal, candidate_path, quality_diagnostics, revision_diagnostics = _write_candidate_with_quality_feedback_revisions(
            trace,
            segment,
            proposal,
            registry=registry,
            client=skill_evolution_client,
            max_revisions=max_quality_feedback_revisions,
        )
        proposal_diagnostics = [*proposal_diagnostics, *revision_diagnostics]
        if proposal is None or candidate_path is None:
            final_diagnostics = [*proposal_diagnostics, *quality_diagnostics]
            rejected_proposal_id = _proposal_id_from_diagnostics(final_diagnostics) or f"quality-gate-failed:{segment.segment_id}"
            records.append(
                CandidateEvolutionRecord(
                    proposal_id=rejected_proposal_id,
                    source_trace_id=trace.trace_id,
                    segment_id=segment.segment_id,
                    candidate_path=_candidate_path_from_diagnostics(final_diagnostics),
                    review_status="quality_gate_failed",
                    rejected=reject_failed,
                    diagnostics=final_diagnostics,
                )
            )
            continue
        diagnostics = _candidate_mcp_compatibility_diagnostics(proposal)
        if diagnostics:
            if reject_failed:
                registry.reject_candidate(proposal.proposal_id, "candidate MCP compatibility audit failed")
            records.append(
                CandidateEvolutionRecord(
                    proposal_id=proposal.proposal_id,
                    source_trace_id=trace.trace_id,
                    segment_id=segment.segment_id,
                    skill_id=proposal.candidate_skill.skill_id,
                    candidate_path=str(candidate_path.parent),
                    review_status="audit_failed",
                    rejected=reject_failed,
                    diagnostics=[*proposal_diagnostics, *quality_diagnostics, *diagnostics],
                )
            )
            continue

        if dispatcher is None or case_path is None:
            records.append(
                CandidateEvolutionRecord(
                    proposal_id=proposal.proposal_id,
                    source_trace_id=trace.trace_id,
                    segment_id=segment.segment_id,
                    skill_id=proposal.candidate_skill.skill_id,
                    candidate_path=str(candidate_path.parent),
                    review_status="candidate_written",
                    diagnostics=[
                        *proposal_diagnostics,
                        *quality_diagnostics,
                        {"type": "verification_skipped", "message": "case_path or dispatcher was not provided"},
                    ],
                )
            )
            continue

        if not proposal.candidate_skill.tool_plan:
            guidance_mode = str(proposal.source_evidence.get("skill_mode") or proposal.candidate_skill.policy.get("skill_mode") or "")
            if auto_promote and guidance_mode == "guidance":
                guidance_records = maintain_guidance_candidates(
                    registry,
                    version=version,
                    proposal_ids=[proposal.proposal_id],
                )
                guidance_record = guidance_records[0] if guidance_records else None
                if guidance_record is not None:
                    records.append(
                        CandidateEvolutionRecord(
                            proposal_id=proposal.proposal_id,
                            source_trace_id=trace.trace_id,
                            segment_id=segment.segment_id,
                            skill_id=proposal.candidate_skill.skill_id,
                            candidate_path=guidance_record.path or str(candidate_path.parent),
                            review_status=guidance_record.action,
                            promoted=guidance_record.action == "promoted_guidance",
                            rejected=guidance_record.action in {
                                "rejected_quality_gate",
                                "reject_by_reviewer",
                                "refine_required_by_reviewer",
                            },
                            diagnostics=[
                                *proposal_diagnostics,
                                {
                                    "type": "guidance_promotion_review",
                                    "action": guidance_record.action,
                                    "target_skill_id": guidance_record.target_skill_id,
                                    "similarity": guidance_record.similarity,
                                },
                                *guidance_record.diagnostics,
                            ],
                        )
                    )
                    continue
            records.append(
                CandidateEvolutionRecord(
                    proposal_id=proposal.proposal_id,
                    source_trace_id=trace.trace_id,
                    segment_id=segment.segment_id,
                    skill_id=proposal.candidate_skill.skill_id,
                    candidate_path=str(candidate_path.parent),
                    review_status="candidate_written",
                    diagnostics=[
                        *proposal_diagnostics,
                        *quality_diagnostics,
                        {
                            "type": "verification_skipped",
                            "message": "agent proposed a guidance skill without a replayable MCP tool plan",
                        },
                    ],
                )
            )
            continue

        reset_diagnostics = reset_case_to_segment_start(Path(case_path), segment)
        replay = verify_candidate_by_replay(
            registry,
            proposal.proposal_id,
            case_path=str(case_path),
            dispatcher=dispatcher,
            trace_store=trace_store,
            trace_id=trace.trace_id,
            baseline_cost=_segment_cost(segment.results),
        )
        promoted = False
        rejected = False
        final_path = candidate_path.parent
        merge_record = None
        if replay.promoted_recommended and auto_promote:
            merge_record = _merge_replay_verified_candidate_if_similar(
                registry,
                proposal,
                version=version,
            )
            if merge_record is not None:
                final_path = merge_record["path"]
            else:
                final_path = registry.promote_candidate(proposal.proposal_id, version=version)
                promoted = True
        elif not replay.promoted_recommended and reject_failed:
            final_path = registry.reject_candidate(proposal.proposal_id, "candidate replay verification failed")
            rejected = True
        records.append(
            CandidateEvolutionRecord(
                proposal_id=proposal.proposal_id,
                source_trace_id=trace.trace_id,
                segment_id=segment.segment_id,
                skill_id=proposal.candidate_skill.skill_id,
                candidate_path=str(final_path),
                review_status=replay.status,
                promoted=promoted,
                rejected=rejected,
                replay=replay,
                diagnostics=[
                    *proposal_diagnostics,
                    *quality_diagnostics,
                    *reset_diagnostics,
                    *replay.diagnostics,
                    *([merge_record["diagnostic"]] if merge_record is not None else []),
                ],
            )
        )

    maintenance = enforce_active_skill_maintenance(registry, version=version) if enforce_thresholds else []
    return SkillEvolutionResult(trace_id=trace.trace_id, candidate_records=records, maintenance_records=maintenance)


def _select_evolution_segments(segments: list[TraceSegment]) -> tuple[list[TraceSegment], list[TraceSegment]]:
    if len(segments) <= MAX_EVOLUTION_SEGMENTS:
        return segments, []
    indexed = list(enumerate(segments))
    ranked = sorted(indexed, key=lambda item: (-_evolution_segment_priority(item[1]), item[0]))
    selected_indexes = {index for index, _segment in ranked[:MAX_EVOLUTION_SEGMENTS]}
    selected = [segment for index, segment in indexed if index in selected_indexes]
    skipped = [segment for index, segment in indexed if index not in selected_indexes]
    return selected, skipped


def _evolution_segment_priority(segment: TraceSegment) -> int:
    tools = {action.tool_name for action in segment.actions}
    trigger_types = {
        str(item.get("type") or item.get("error_type") or "")
        for key in ("findings", "failure_signatures", "diagnostics")
        for item in segment.trigger.get(key, [])
        if isinstance(item, dict)
    }
    if tools & {"set_internal_field_from_boundary_value", "set_simple_numerical_stabilization", "set_limit_velocity_startup_guard", "set_limited_nonorthogonal_schemes"}:
        return 100
    if trigger_types & {
        "dictionary_macro_block_alias_regex_risk",
        "function_object_sampled_object_missing",
        "fvsolution_pressure_reference_missing",
        "fvsolution_pressure_control_legacy_density_limit",
        "thermophysical_thermotype_duplicate",
    }:
        return 90
    if segment.segment_type == "setup":
        return 70
    if tools & {"patch_dictionary_block", "remove_control_dict_functions", "remove_dictionary_block", "write_openfoam_file"}:
        return 60
    return 10


def _merge_replay_verified_candidate_if_similar(
    registry: SkillRegistry,
    proposal: SkillProposal,
    *,
    version: str,
    similarity_threshold: float = 0.62,
) -> dict[str, Any] | None:
    """Merge replay-approved macro candidates into an existing active skill when they are duplicates."""

    active_skills = registry.load_active_skills(version=version)
    match = best_skill_match(proposal.candidate_skill, active_skills)
    if match is None:
        return None
    target_skill, similarity = match
    if similarity < similarity_threshold:
        return None
    diagnostic = {
        "type": "macro_candidate_merged_into_active",
        "target_skill_id": target_skill.skill_id,
        "candidate_skill_id": proposal.candidate_skill.skill_id,
        "similarity": similarity,
        "threshold": similarity_threshold,
    }
    path = merge_candidate_into_active(
        registry,
        proposal,
        target_skill_id=target_skill.skill_id,
        similarity=similarity,
        version=version,
        diagnostics=[diagnostic],
    )
    return {"path": path, "diagnostic": diagnostic}


def reset_case_to_segment_start(case_path: Path, segment: TraceSegment) -> list[dict[str, Any]]:
    """Best-effort reset of files modified by a segment before candidate replay."""

    diagnostics: list[dict[str, Any]] = []
    for action, result in reversed(list(zip(segment.actions, segment.results, strict=False))):
        if result.status != "success":
            continue
        artifacts = result.artifacts
        target = _target_path_from_result(case_path, action.tool_name, artifacts)
        if target is None:
            continue
        backup = artifacts.get("backup_path")
        if backup:
            backup_path = Path(str(backup))
            if backup_path.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_path, target)
                diagnostics.append({"type": "reset_restored_backup", "target": str(target), "backup": str(backup_path)})
                continue
        if action.tool_name in {"create_field_file", "write_openfoam_file"} and target.exists():
            target.unlink()
            diagnostics.append({"type": "reset_removed_created_file", "target": str(target)})
    return diagnostics


def enforce_active_skill_thresholds(registry: SkillRegistry, *, version: str = "baseline") -> list[SkillMaintenanceRecord]:
    records: list[SkillMaintenanceRecord] = []
    root = registry.root / "active" / version
    if not root.exists():
        return records
    for metadata_path in sorted(root.rglob("metadata.yaml")):
        skill_dir = metadata_path.parent
        record = read_skill_record(skill_dir)
        skill_id = str(record.metadata.get("skill_id", skill_dir.name))
        score_block = record.score.get("score", {})
        thresholds = record.score.get("thresholds", {})
        current = int(score_block.get("current", score_block.get("initial", 60)))
        retire = int(thresholds.get("retire", 0))
        restrict = int(thresholds.get("restrict", 25))
        retirement_threshold = max(retire, restrict)
        refine = int(thresholds.get("refine", 45))
        if current <= retirement_threshold:
            target = registry.root / "retired" / version / skill_dir.parent.name / skill_dir.name
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            record.review["review_status"] = "retired_by_score"
            record.review.setdefault("maintenance", {})["latest"] = {
                "action": "retired_by_score",
                "created_at": utc_now().isoformat(),
                "score": current,
                "threshold": retirement_threshold,
            }
            write_skill_record(skill_dir, record)
            shutil.move(str(skill_dir), str(target))
            append_history_event(target, {"created_at": utc_now().isoformat(), "type": "retired_by_score", "score": current})
            records.append(SkillMaintenanceRecord(skill_id=skill_id, action="retired", score=current, threshold=retirement_threshold, path=str(target)))
        elif current <= refine:
            _mark_skill_for_review(skill_dir, action="refine", score=current, threshold=refine)
            records.append(SkillMaintenanceRecord(skill_id=skill_id, action="refine", score=current, threshold=refine, path=str(skill_dir)))
    return records


def enforce_active_skill_quality_gates(registry: SkillRegistry, *, version: str = "baseline") -> list[SkillMaintenanceRecord]:
    """Retire active skills that fail the current candidate quality gate."""

    records: list[SkillMaintenanceRecord] = []
    root = registry.root / "active" / version
    if not root.exists():
        return records
    for metadata_path in sorted(root.rglob("metadata.yaml")):
        skill_dir = metadata_path.parent
        if not skill_dir.exists():
            continue
        record = read_skill_record(skill_dir)
        skill = record_to_skill(record)
        proposal = SkillProposal(
            proposal_id=f"active-quality:{skill.skill_id}",
            source_trace_ids=list(record.metadata.get("created_from", {}).get("trace_ids", [])),
            candidate_skill=skill,
            source_evidence={
                "extraction_method": record.metadata.get("created_from", {}).get("source_type"),
                "skill_mode": record.metadata.get("skill_mode") or record.policy.get("skill_mode"),
                "semantic_doc": record.semantic_doc,
                "mechanism": record.policy.get("mechanism"),
                "scope": record.policy.get("scope"),
                "risk": record.policy.get("risk"),
            },
        )
        issues = evaluate_candidate_quality(proposal)
        if not has_blocking_quality_issue(issues):
            continue
        diagnostics = quality_issues_to_diagnostics(issues)
        skill_type = str(record.metadata.get("skill_type", skill_dir.parent.name))
        target = registry.root / "retired" / version / skill_type / skill_dir.name
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        record.review["review_status"] = "retired_by_quality_gate"
        record.review["blocking_issues"] = diagnostics
        record.review.setdefault("maintenance", {})["latest"] = {
            "action": "retired_by_quality_gate",
            "created_at": utc_now().isoformat(),
            "diagnostics": diagnostics,
        }
        write_skill_record(skill_dir, record)
        shutil.move(str(skill_dir), str(target))
        append_history_event(
            target,
            {
                "created_at": utc_now().isoformat(),
                "type": "retired_by_quality_gate",
                "diagnostics": diagnostics,
            },
        )
        records.append(
            SkillMaintenanceRecord(
                skill_id=skill.skill_id,
                action="retired_by_quality_gate",
                path=str(target),
                diagnostics=diagnostics,
            )
        )
    return records


def enforce_active_skill_mcp_audit(registry: SkillRegistry, *, version: str = "baseline") -> list[SkillMaintenanceRecord]:
    """Repair active skill metadata that is incompatible with the current MCP surface."""

    from .audit import audit_active_skill_mcp_compatibility

    records: list[SkillMaintenanceRecord] = []
    issues_by_skill: dict[str, list[Any]] = {}
    for issue in audit_active_skill_mcp_compatibility(registry, version=version):
        issues_by_skill.setdefault(issue.skill_id, []).append(issue)

    for skill_id, issues in sorted(issues_by_skill.items()):
        skill_dir = registry._find_active_skill_dir(skill_id, version=version)  # noqa: SLF001 - registry-local maintenance
        if skill_dir is None:
            continue
        record = read_skill_record(skill_dir)
        diagnostics = [issue.__dict__ for issue in issues]
        changed = False
        actions: list[str] = []

        unknown_tools = {str(issue.evidence.get("tool_name")) for issue in issues if issue.issue_type == "unknown_mcp_tool"}
        if "checkMesh" in unknown_tools:
            _replace_declared_tool(record.policy, "checkMesh", ["run_openfoam_utility", "summarize_check_mesh_log"])
            _replace_declared_tool(record.mcp, "checkMesh", ["run_openfoam_utility", "summarize_check_mesh_log"])
            if record.legacy_skill is not None:
                _replace_declared_tool(record.legacy_skill.policy, "checkMesh", ["run_openfoam_utility", "summarize_check_mesh_log"])
            changed = True
            actions.append("mapped_checkmesh_to_mcp_utility_tools")

        missing_plan_args = [issue for issue in issues if issue.issue_type == "tool_plan_missing_required_argument"]
        if missing_plan_args:
            mode = str(record.metadata.get("skill_mode") or record.policy.get("skill_mode") or "")
            record.mcp["recommended_sequence"] = []
            if record.legacy_skill is not None:
                record.legacy_skill.tool_plan = []
            changed = True
            if mode == "guidance":
                actions.append("cleared_guidance_tool_plan_templates")
            else:
                record.policy["automatic_adoption"] = "disabled_until_review"
                record.review["review_status"] = "refine"
                actions.append("cleared_and_restricted_incomplete_macro_tool_plan")

        if not changed:
            continue

        record.metadata["updated_at"] = utc_now().isoformat()
        record.review.setdefault("maintenance", {})["latest_mcp_audit"] = {
            "action": "mcp_audit_repair",
            "actions": actions,
            "created_at": utc_now().isoformat(),
            "diagnostics": diagnostics,
        }
        write_skill_record(skill_dir, record)
        append_history_event(
            skill_dir,
            {
                "created_at": utc_now().isoformat(),
                "type": "mcp_audit_repair",
                "actions": actions,
                "diagnostics": diagnostics,
            },
        )
        records.append(
            SkillMaintenanceRecord(
                skill_id=skill_id,
                action="mcp_audit_repair",
                path=str(skill_dir),
                diagnostics=diagnostics,
            )
        )
    return records


def enforce_active_skill_maintenance(registry: SkillRegistry, *, version: str = "baseline") -> list[SkillMaintenanceRecord]:
    audit_records = enforce_active_skill_mcp_audit(registry, version=version)
    quality_records = enforce_active_skill_quality_gates(registry, version=version)
    threshold_records = enforce_active_skill_thresholds(registry, version=version)
    return [*audit_records, *quality_records, *threshold_records]


def _replace_declared_tool(block: dict[str, Any], old: str, replacements: list[str]) -> None:
    for key in ("allowed_tools", "required_tools", "recommended_sequence"):
        values = block.get(key)
        if not isinstance(values, list):
            continue
        updated: list[str] = []
        for value in values:
            text = str(value)
            if text == old:
                updated.extend(replacements)
            else:
                updated.append(text)
        block[key] = _unique_string_list(updated)


def _unique_string_list(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _proposal_from_segment(
    trace: WorkflowTrace,
    segment: TraceSegment,
    *,
    client: JsonChatClient | None,
    allow_rule_fallback: bool,
) -> tuple[SkillProposal | None, list[dict[str, Any]]]:
    diagnostics: list[dict[str, Any]] = []
    if allow_rule_fallback and _prefer_rule_based_evolution(segment):
        proposal = _rule_based_proposal_for_segment(segment)
        if proposal is not None:
            proposal.source_evidence["extraction_method"] = "rule_based_fast_path"
            diagnostics.append(
                {
                    "type": "skill_extraction_method",
                    "method": "rule_based_fast_path",
                    "message": "used deterministic extractor before LLM for a narrow structural repair segment",
                }
            )
            return proposal, diagnostics
    if client is not None:
        try:
            proposal = SkillEvolutionAgent(client).propose_from_segment(trace=trace, segment=segment)
            if proposal is not None:
                diagnostics.append({"type": "skill_extraction_method", "method": "skill_evolution_agent"})
                return proposal, diagnostics
            diagnostics.append(
                {
                    "type": "skill_evolution_agent_declined",
                    "message": "agent judged the segment was not reusable enough to propose a skill",
                }
            )
            return None, diagnostics
        except Exception as exc:  # pragma: no cover - defensive path for remote LLM/API failures
            diagnostics.append(
                {
                    "type": "skill_evolution_agent_failed",
                    "message": str(exc),
                    "fallback": "rule_based_extractor" if allow_rule_fallback else "disabled",
                }
            )
            if not allow_rule_fallback:
                return None, diagnostics
    elif not allow_rule_fallback:
        diagnostics.append(
            {
                "type": "skill_evolution_agent_missing",
                "message": "skill evolution client was not provided and rule fallback is disabled",
            }
        )
        return None, diagnostics
    if segment.segment_type == "repair":
        proposal = propose_repair_skill_from_segment(segment)
    if segment.segment_type == "setup":
        proposal = propose_setup_skill_from_segment(segment)
    if segment.segment_type not in {"repair", "setup"}:
        proposal = None
    if proposal is not None:
        proposal.source_evidence["extraction_method"] = "rule_based_fallback"
    return proposal, diagnostics


def _write_candidate_with_quality_feedback_revisions(
    trace: WorkflowTrace,
    segment: TraceSegment,
    proposal: SkillProposal,
    *,
    registry: SkillRegistry,
    client: JsonChatClient | None,
    max_revisions: int = MAX_QUALITY_FEEDBACK_REVISIONS,
) -> tuple[SkillProposal | None, Path | None, list[dict[str, Any]], list[dict[str, Any]]]:
    revision_diagnostics: list[dict[str, Any]] = []
    revision_index = 0
    latest_quality_diagnostics: list[dict[str, Any]] = []

    while True:
        candidate_path = registry.write_candidate(proposal)
        _enrich_candidate_record_from_proposal(registry, proposal)
        quality_issues = [
            *evaluate_candidate_quality(proposal),
            *_candidate_skill_md_hygiene_issues(candidate_path.parent / "skill" / "skill.md"),
        ]
        latest_quality_diagnostics = quality_issues_to_diagnostics(quality_issues)
        if not has_blocking_quality_issue(quality_issues):
            if revision_index:
                revision_diagnostics.append(
                    {
                        "type": "quality_gate_feedback_revision_accepted",
                        "proposal_id": proposal.proposal_id,
                        "skill_id": proposal.candidate_skill.skill_id,
                        "revision_index": revision_index,
                    }
                )
            return proposal, candidate_path, latest_quality_diagnostics, revision_diagnostics

        _write_quality_gate_review(registry, proposal.proposal_id, latest_quality_diagnostics)
        if client is None or revision_index >= max(0, max_revisions):
            final_path = registry.reject_candidate(proposal.proposal_id, "candidate quality gate failed")
            revision_diagnostics.append(
                {
                    "type": "quality_gate_feedback_revision_exhausted",
                    "proposal_id": proposal.proposal_id,
                    "skill_id": proposal.candidate_skill.skill_id,
                    "revision_index": revision_index,
                    "candidate_path": str(final_path),
                }
            )
            return None, None, latest_quality_diagnostics, revision_diagnostics

        next_revision = revision_index + 1
        try:
            revised = SkillEvolutionAgent(client).revise_from_quality_feedback(
                trace=trace,
                segment=segment,
                proposal=proposal,
                quality_gate_feedback=latest_quality_diagnostics,
                revision_index=next_revision,
            )
        except Exception as exc:  # pragma: no cover - defensive path for remote LLM/API failures
            final_path = registry.reject_candidate(proposal.proposal_id, "candidate quality gate failed; revision failed")
            revision_diagnostics.append(
                {
                    "type": "quality_gate_feedback_revision_failed",
                    "proposal_id": proposal.proposal_id,
                    "skill_id": proposal.candidate_skill.skill_id,
                    "revision_index": next_revision,
                    "message": str(exc),
                    "candidate_path": str(final_path),
                }
            )
            return None, None, latest_quality_diagnostics, revision_diagnostics

        if revised is None:
            final_path = registry.reject_candidate(proposal.proposal_id, "candidate quality gate failed; revision declined")
            revision_diagnostics.append(
                {
                    "type": "quality_gate_feedback_revision_declined",
                    "proposal_id": proposal.proposal_id,
                    "skill_id": proposal.candidate_skill.skill_id,
                    "revision_index": next_revision,
                    "candidate_path": str(final_path),
                }
            )
            return None, None, latest_quality_diagnostics, revision_diagnostics

        superseded_path = registry.reject_candidate(
            proposal.proposal_id,
            f"superseded by quality feedback revision {revised.proposal_id}",
        )
        revision_diagnostics.append(
            {
                "type": "quality_gate_feedback_revision_requested",
                "proposal_id": proposal.proposal_id,
                "skill_id": proposal.candidate_skill.skill_id,
                "revision_index": next_revision,
                "replacement_proposal_id": revised.proposal_id,
                "candidate_path": str(superseded_path),
                "quality_gate_feedback": latest_quality_diagnostics,
            }
        )
        proposal = revised
        revision_index = next_revision


def _proposal_id_from_diagnostics(diagnostics: list[dict[str, Any]]) -> str | None:
    for item in reversed(diagnostics):
        proposal_id = item.get("proposal_id")
        if proposal_id:
            return str(proposal_id)
    return None


def _candidate_path_from_diagnostics(diagnostics: list[dict[str, Any]]) -> str | None:
    for item in reversed(diagnostics):
        candidate_path = item.get("candidate_path")
        if candidate_path:
            return str(candidate_path)
    return None


def _rule_based_proposal_for_segment(segment: TraceSegment) -> SkillProposal | None:
    if segment.segment_type == "repair":
        return propose_repair_skill_from_segment(segment)
    if segment.segment_type == "setup":
        return propose_setup_skill_from_segment(segment)
    return None


def _prefer_rule_based_evolution(segment: TraceSegment) -> bool:
    if segment.segment_type != "repair":
        return False
    modification_tools = [
        action.tool_name
        for action in segment.actions
        if action.tool_name
        in {
            "patch_dictionary_entry",
            "patch_dictionary_block",
            "remove_control_dict_functions",
            "remove_dictionary_block",
            "remove_boundary_patch_entry",
            "remove_boundary_patch_block",
            "set_simple_numerical_stabilization",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_limit_velocity_startup_guard",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_transport_solver_fallback",
        }
    ]
    if not modification_tools:
        return False
    if any(action.tool_name in {"create_field_file", "write_openfoam_file", "patch_boundary_field"} for action in segment.actions):
        return False
    structural_error_types = {
        "dictionary_parse_error",
        "dictionary_text_encoding_risk",
        "dictionary_redundant_nested_block",
        "dictionary_block_path_literal",
        "function_object_sampled_object_missing",
        "function_object_sample_cell_missing",
        "implicit_option_not_allowed_for_vector",
    }
    signatures = segment.trigger.get("failure_signatures", [])
    findings = segment.trigger.get("findings", [])
    error_types = {
        str(item.get("error_type") or item.get("type") or "")
        for item in [*(signatures or []), *(findings or [])]
        if isinstance(item, dict)
    }
    return bool(error_types & structural_error_types)


def _enrich_candidate_record_from_proposal(registry: SkillRegistry, proposal: SkillProposal) -> None:
    skill_dir = registry.root / "candidates" / proposal.proposal_id / "skill"
    if not (skill_dir / "metadata.yaml").is_file():
        return
    record = read_skill_record(skill_dir)
    source_evidence = proposal.source_evidence
    semantic_doc = source_evidence.get("semantic_doc")
    if isinstance(semantic_doc, str) and semantic_doc.strip():
        record = replace(record, semantic_doc=semantic_doc.strip() + "\n")
    record.metadata["created_from"] = {
        "source_type": source_evidence.get("extraction_method", "unknown"),
        "trace_ids": list(proposal.source_trace_ids),
        "segment_id": source_evidence.get("segment_id"),
        "case_id": source_evidence.get("case_id"),
    }
    record.metadata["skill_mode"] = source_evidence.get("skill_mode", proposal.candidate_skill.policy.get("skill_mode"))
    record.metadata["stage"] = proposal.candidate_skill.skill_type
    record.metadata["object"] = source_evidence.get("object") or classify_object_from_keys(proposal.candidate_skill.retrieval_keys)
    if source_evidence.get("mechanism"):
        record.metadata["mechanism"] = source_evidence["mechanism"]
    record.review.setdefault("promotion_decision", {}).setdefault("basis", [])
    record.review["promotion_decision"]["basis"].append(
        {
            "type": "candidate_extraction",
            "method": source_evidence.get("extraction_method"),
            "agent_reason": source_evidence.get("agent_reason"),
            "segment_id": source_evidence.get("segment_id"),
        }
    )
    write_skill_record(skill_dir, record)


def _write_quality_gate_review(
    registry: SkillRegistry,
    proposal_id: str,
    diagnostics: list[dict[str, Any]],
) -> None:
    skill_dir = registry.root / "candidates" / proposal_id / "skill"
    if not (skill_dir / "metadata.yaml").is_file():
        return
    record = read_skill_record(skill_dir)
    record.review["review_status"] = "quality_gate_failed"
    record.review["blocking_issues"] = diagnostics
    record.review.setdefault("promotion_decision", {})["status"] = "rejected"
    record.review.setdefault("promotion_decision", {})["basis"] = []
    record.review["promotion_decision"]["basis"].append(
        {
            "type": "candidate_quality_gate",
            "status": "rejected",
            "diagnostics": diagnostics,
        }
    )
    write_skill_record(skill_dir, record)


def _candidate_skill_md_hygiene_issues(path: Path) -> list[CandidateQualityIssue]:
    if not path.is_file():
        return []
    issues: list[CandidateQualityIssue] = []
    for hygiene_issue in skill_markdown_hygiene_issues(path.read_text(encoding="utf-8")):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type=hygiene_issue.issue_type,
                message=f"{hygiene_issue.message} This issue was found in the written skill.md file.",
                evidence={
                    "path": str(path),
                    "markers": hygiene_issue.markers[:8],
                    "revision_options": [
                        "Rewrite skill_md with plain ASCII punctuation before promotion.",
                        "Do not rely on shell or filesystem encoding to fix this; the generated markdown text itself must be clean.",
                    ],
                },
            )
        )
    return issues


def _candidate_mcp_compatibility_diagnostics(proposal: SkillProposal) -> list[dict[str, Any]]:
    from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS

    diagnostics: list[dict[str, Any]] = []
    allowed_tools = set(proposal.candidate_skill.policy.get("allowed_tools", []))
    allowed_tools.update(proposal.candidate_skill.policy.get("required_tools", []))
    for action in proposal.candidate_skill.tool_plan:
        schema = OPENFOAM_MCP_TOOLS.get(action.tool_name)
        if schema is None:
            diagnostics.append({"type": "unknown_mcp_tool", "tool_name": action.tool_name})
            continue
        if allowed_tools and action.tool_name not in allowed_tools:
            diagnostics.append({"type": "tool_not_allowed_by_policy", "tool_name": action.tool_name})
        missing = [key for key in schema.get("required", []) if key not in action.arguments]
        if missing:
            diagnostics.append({"type": "missing_required_mcp_arguments", "tool_name": action.tool_name, "missing": missing})
    return diagnostics


def _target_path_from_result(case_path: Path, tool_name: str, artifacts: dict[str, Any]) -> Path | None:
    if artifacts.get("target_path"):
        return Path(str(artifacts["target_path"]))
    relative_path = artifacts.get("relative_path")
    if relative_path:
        return case_path / str(relative_path)
    if tool_name == "create_field_file" and artifacts.get("field_name"):
        return case_path / "0" / str(artifacts["field_name"])
    return None


def _segment_cost(results: list[MCPResult]) -> dict[str, Any]:
    return {
        "mcp_action_count": len(results),
        "openfoam_execution_count": sum(1 for item in results if item.tool_name == "run_openfoam_solver"),
        "static_validation_count": sum(1 for item in results if item.tool_name == "validate_case_static"),
        "failed_result_count": sum(1 for item in results if item.status != "success"),
    }


def _mark_skill_for_review(skill_dir: Path, *, action: str, score: int, threshold: int) -> None:
    record = read_skill_record(skill_dir)
    record.review["review_status"] = action
    record.review.setdefault("maintenance", {})["latest"] = {
        "action": action,
        "score": score,
        "threshold": threshold,
        "created_at": utc_now().isoformat(),
    }
    if action == "restrict":
        record.policy.setdefault("fallback", {})["if_uncertain"] = "skip_or_ask"
        record.policy["automatic_adoption"] = "disabled_until_review"
    write_skill_record(skill_dir, record)
    append_history_event(
        skill_dir,
        {
            "created_at": utc_now().isoformat(),
            "type": f"{action}_requested_by_score",
            "score": score,
            "threshold": threshold,
        },
    )
