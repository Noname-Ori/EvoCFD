from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Protocol

from evocfd.contracts import Skill, SkillProposal
from evocfd.contracts.models import utc_now

from .quality_gate import evaluate_candidate_quality, has_blocking_quality_issue, quality_issues_to_diagnostics
from .records import append_history_event, read_skill_record, skill_to_record, write_skill_record
from .registry import SkillRegistry
from .scope_policy import scope_level
from .taxonomy import classify_object_from_keys


@dataclass(frozen=True)
class CandidateMaintenanceRecord:
    proposal_id: str
    skill_id: str | None
    action: str
    target_skill_id: str | None = None
    similarity: float | None = None
    path: str | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class CandidateReviewerDecision:
    action: str
    target_skill_id: str | None = None
    confidence: float | None = None
    reason: str = ""
    risks: list[str] = field(default_factory=list)


REVIEWER_SYSTEM_PROMPT = """You are the EvoCFD Skill Candidate Reviewer.
You review one candidate guidance skill after deterministic quality checks.
Return only JSON:
{
  "action": "merge | promote | reject | refine_required | defer_to_rules",
  "target_skill_id": "active skill id when action is merge",
  "confidence": 0.0,
  "reason": "short observable reason",
  "risks": ["short risks"]
}
Rules:
- Do not approve unsafe or overly broad skills.
- Never promote or merge system-generated universal/global/basic-workflow guidance into the evolved skill layer.
- General OpenFOAM workflow, syntax, diagnostic, validation, and tool-use lessons belong in the human-maintained basic guideline layer. Reject them or require a narrower non-universal scope.
- Prefer merge only when the candidate is repeated evidence for the same precise failure signature and does not expand the active skill scope.
- Prefer promote when it covers a genuinely missing object/operation family and the candidate is specific enough.
- Do not merge adjacent repairs just because they share a solver or OpenFOAM file; different target entries or fields should stay separate skills.
- Use reject or refine_required when the skill is too broad, mismatched, dangerous, or semantically unclear.
- A controlDict include repair is different from fvSolution solver repair.
- simpleFoam p/U/k/epsilon fvSolution missing solver repair is different from implicit AMI pressure bad-cast repair.
- scalarTransportFoam or laplacianFoam T scalar solver repair should not be merged into simpleFoam pressure-velocity repair.
- The deterministic hard rules still apply; your decision is advisory and must fit the provided candidates.
"""


def maintain_guidance_candidates(
    registry: SkillRegistry,
    *,
    version: str = "baseline",
    proposal_ids: Iterable[str] | None = None,
    similarity_threshold: float = 0.62,
    reviewer_client: JsonChatClient | None = None,
    reviewer_min_merge_similarity: float = 0.45,
) -> list[CandidateMaintenanceRecord]:
    """Promote or merge guidance candidates using conservative taxonomy overlap."""

    records: list[CandidateMaintenanceRecord] = []
    selected_proposal_ids = list(proposal_ids) if proposal_ids is not None else list(registry.list_candidates())
    available_proposal_ids = set(registry.list_candidates())
    for proposal_id in selected_proposal_ids:
        if proposal_id not in available_proposal_ids:
            records.append(
                CandidateMaintenanceRecord(
                    proposal_id=proposal_id,
                    skill_id=None,
                    action="missing",
                    diagnostics=[{"type": "candidate_not_found", "proposal_id": proposal_id}],
                )
            )
            continue
        proposal = registry.load_candidate(proposal_id)
        skill = proposal.candidate_skill
        mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or "")
        quality_issues = evaluate_candidate_quality(proposal)
        quality_diagnostics = quality_issues_to_diagnostics(quality_issues)
        if has_blocking_quality_issue(quality_issues):
            path = registry.reject_candidate(proposal_id, "candidate guidance quality gate failed")
            records.append(
                CandidateMaintenanceRecord(
                    proposal_id=proposal_id,
                    skill_id=skill.skill_id,
                    action="rejected_quality_gate",
                    path=str(path),
                    diagnostics=quality_diagnostics,
                )
            )
            continue

        compatibility_diagnostics = _candidate_mcp_compatibility_diagnostics(proposal)
        if compatibility_diagnostics:
            path = registry.reject_candidate(proposal_id, "candidate MCP compatibility audit failed")
            records.append(
                CandidateMaintenanceRecord(
                    proposal_id=proposal_id,
                    skill_id=skill.skill_id,
                    action="rejected_mcp_audit",
                    path=str(path),
                    diagnostics=[*quality_diagnostics, *compatibility_diagnostics],
                )
            )
            continue

        active_skills = registry.load_active_skills(version=version)
        matches = ranked_skill_matches(skill, active_skills)
        match = matches[0] if matches else None
        planned_action = "merge" if match and match[1] >= similarity_threshold else "promote"
        decision, reviewer_diagnostics = review_candidate_decision(
            reviewer_client,
            proposal=proposal,
            active_matches=matches,
            planned_action=planned_action,
            similarity_threshold=similarity_threshold,
        )
        quality_diagnostics = [*quality_diagnostics, *reviewer_diagnostics]
        if decision and decision.action in {"reject", "refine_required"}:
            path = registry.reject_candidate(proposal_id, f"candidate reviewer requested {decision.action}")
            records.append(
                CandidateMaintenanceRecord(
                    proposal_id=proposal_id,
                    skill_id=skill.skill_id,
                    action=f"{decision.action}_by_reviewer",
                    path=str(path),
                    diagnostics=quality_diagnostics,
                )
            )
            continue

        selected_match = match
        if decision and decision.action == "merge":
            selected_match = _select_reviewer_match(decision.target_skill_id, matches, min_similarity=reviewer_min_merge_similarity)
            if selected_match is None:
                quality_diagnostics.append(
                    {
                        "type": "candidate_reviewer",
                        "severity": "warning",
                        "issue_type": "reviewer_merge_target_rejected",
                        "message": "Reviewer requested merge, but the target was unavailable or below minimum similarity.",
                        "evidence": {
                            "target_skill_id": decision.target_skill_id,
                            "minimum_similarity": reviewer_min_merge_similarity,
                        },
                    }
                )
                selected_match = match if match and match[1] >= similarity_threshold else None
        elif decision and decision.action == "promote":
            selected_match = None

        if selected_match and selected_match[1] >= reviewer_min_merge_similarity and (
            selected_match[1] >= similarity_threshold or (decision and decision.action == "merge")
        ):
            path = merge_candidate_into_active(
                registry,
                proposal,
                target_skill_id=selected_match[0].skill_id,
                similarity=selected_match[1],
                version=version,
                diagnostics=quality_diagnostics,
            )
            records.append(
                CandidateMaintenanceRecord(
                    proposal_id=proposal_id,
                    skill_id=skill.skill_id,
                    action="merged_into_active",
                    target_skill_id=selected_match[0].skill_id,
                    similarity=selected_match[1],
                    path=str(path),
                    diagnostics=quality_diagnostics,
                )
            )
            continue

        path = registry.promote_candidate(proposal_id, version=version)
        registry.append_skill_history(
            skill.skill_id,
            {
                "type": "guidance_candidate_promoted",
                "proposal_id": proposal_id,
                "basis": "quality gate passed and no similar active skill exceeded threshold",
            },
            version=version,
        )
        records.append(
            CandidateMaintenanceRecord(
                proposal_id=proposal_id,
                skill_id=skill.skill_id,
                action="promoted_guidance",
                path=str(path),
                diagnostics=quality_diagnostics,
            )
        )
    return records


def merge_candidate_into_active(
    registry: SkillRegistry,
    proposal: SkillProposal,
    *,
    target_skill_id: str,
    similarity: float,
    version: str,
    diagnostics: list[dict[str, Any]] | None = None,
) -> Path:
    target_dir = registry._find_active_skill_dir(target_skill_id, version=version)  # noqa: SLF001 - registry-local maintenance
    if target_dir is None:
        raise FileNotFoundError(f"active skill not found for merge: {target_skill_id}")
    record = read_skill_record(target_dir)
    candidate_record_path = registry.root / "candidates" / proposal.proposal_id / "skill"
    candidate_record = (
        read_skill_record(candidate_record_path)
        if _is_complete_skill_record(candidate_record_path)
        else skill_to_record(proposal.candidate_skill, status="candidate")
    )
    record = _merge_skill_record_content(record, candidate_record, proposal=proposal)
    record.review.setdefault("merged_candidates", []).append(
        {
            "proposal_id": proposal.proposal_id,
            "candidate_skill_id": proposal.candidate_skill.skill_id,
            "similarity": similarity,
            "source_trace_ids": list(proposal.source_trace_ids),
            "created_at": utc_now().isoformat(),
            "diagnostics": diagnostics or [],
        }
    )
    write_skill_record(target_dir, record)
    append_history_event(
        target_dir,
        {
            "created_at": utc_now().isoformat(),
            "type": "candidate_merged",
            "proposal_id": proposal.proposal_id,
            "candidate_skill_id": proposal.candidate_skill.skill_id,
            "similarity": similarity,
        },
    )

    proposal.status = "applied"
    proposal.source_evidence = {
        **proposal.source_evidence,
        "merged_into_skill_id": target_skill_id,
        "merge_similarity": similarity,
    }
    source = registry.root / "candidates" / proposal.proposal_id
    target = registry.root / "applied" / proposal.proposal_id
    if target.exists():
        shutil.rmtree(target)
    shutil.move(str(source), str(target))
    (target / "proposal.json").write_text(proposal.model_dump_json(indent=2), encoding="utf-8")
    return target


def _merge_skill_record_content(active: Any, candidate: Any, *, proposal: SkillProposal) -> Any:
    active.metadata["updated_at"] = utc_now().isoformat()
    candidate_doc = candidate.semantic_doc.strip()
    semantic_doc = active.semantic_doc
    if candidate_doc:
        semantic_doc = (
            active.semantic_doc.rstrip()
            + "\n\n## Merged Candidate Evidence\n\n"
            + f"Source proposal: `{proposal.proposal_id}`\n\n"
            + candidate_doc
            + "\n"
        )
    return replace(active, semantic_doc=semantic_doc, legacy_skill=None)


def _merge_retrieval(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, list):
            target[key] = _unique_strings([*target.get(key, []), *value])
        elif key not in target:
            target[key] = value


def _is_complete_skill_record(path: Path) -> bool:
    required = {
        "metadata.yaml",
        "skill.md",
        "key.yaml",
        "policy.yaml",
        "mcp.yaml",
        "validation.yaml",
        "review.yaml",
        "score.yaml",
    }
    return path.is_dir() and all((path / name).is_file() for name in required)


def _unique_strings(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _candidate_mcp_compatibility_diagnostics(proposal: SkillProposal) -> list[dict[str, Any]]:
    from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS

    skill = proposal.candidate_skill
    diagnostics: list[dict[str, Any]] = []
    declared_allowed = set(skill.policy.get("allowed_tools", []))
    required_tools = set(skill.policy.get("required_tools", []))
    plan_tools = {action.tool_name for action in skill.tool_plan}
    for tool_name in sorted(declared_allowed | required_tools | plan_tools):
        if tool_name not in OPENFOAM_MCP_TOOLS:
            diagnostics.append(
                {
                    "type": "candidate_mcp_audit",
                    "severity": "error",
                    "issue_type": "unknown_mcp_tool",
                    "message": f"candidate references unknown MCP tool: {tool_name}",
                    "evidence": {"tool_name": tool_name},
                }
            )
    if declared_allowed:
        for tool_name in sorted(plan_tools - declared_allowed):
            diagnostics.append(
                {
                    "type": "candidate_mcp_audit",
                    "severity": "error",
                    "issue_type": "tool_plan_not_allowed",
                    "message": f"tool_plan uses {tool_name}, but policy allowlist does not include it",
                    "evidence": {"tool_name": tool_name},
                }
            )
    for action in skill.tool_plan:
        schema = OPENFOAM_MCP_TOOLS.get(action.tool_name)
        if not schema:
            continue
        missing = [key for key in schema.get("required", []) if key not in action.arguments]
        if missing:
            diagnostics.append(
                {
                    "type": "candidate_mcp_audit",
                    "severity": "error",
                    "issue_type": "tool_plan_missing_required_argument",
                    "message": f"{action.tool_name} action is missing required argument(s): {', '.join(missing)}",
                    "evidence": {"tool_name": action.tool_name, "missing": missing},
                }
            )
    return diagnostics


def best_skill_match(candidate: Skill, active_skills: list[Skill]) -> tuple[Skill, float] | None:
    scored = ranked_skill_matches(candidate, active_skills)
    if not scored:
        return None
    return scored[0]


def ranked_skill_matches(candidate: Skill, active_skills: list[Skill]) -> list[tuple[Skill, float]]:
    scored = [
        (skill, skill_similarity(candidate, skill))
        for skill in active_skills
        if skill.skill_type == candidate.skill_type and _skills_merge_compatible(candidate, skill)
    ]
    scored = [(skill, score) for skill, score in scored if score > 0]
    return sorted(scored, key=lambda item: item[1], reverse=True)


def review_candidate_decision(
    reviewer_client: JsonChatClient | None,
    *,
    proposal: SkillProposal,
    active_matches: list[tuple[Skill, float]],
    planned_action: str,
    similarity_threshold: float,
) -> tuple[CandidateReviewerDecision | None, list[dict[str, Any]]]:
    if reviewer_client is None:
        return None, []
    payload = {
        "candidate": _skill_review_payload(proposal.candidate_skill),
        "source_evidence": proposal.source_evidence,
        "deterministic_plan": {
            "action": planned_action,
            "similarity_threshold": similarity_threshold,
        },
        "active_skill_matches": [
            {
                "similarity": score,
                "skill": _skill_review_payload(skill),
                "object": classify_object_from_keys(skill.retrieval_keys),
            }
            for skill, score in active_matches[:5]
        ],
    }
    try:
        raw = reviewer_client.chat_json(
            [
                {"role": "system", "content": REVIEWER_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            temperature=0.0,
        )
    except Exception as exc:  # pragma: no cover - defensive path for remote reviewer failures
        return None, [
            {
                "type": "candidate_reviewer",
                "severity": "warning",
                "issue_type": "reviewer_failed",
                "message": str(exc),
                "evidence": {},
            }
        ]
    decision = _reviewer_decision_from_payload(raw)
    diagnostics = [
        {
            "type": "candidate_reviewer",
            "severity": "info",
            "issue_type": "reviewer_decision",
            "message": decision.reason,
            "evidence": {
                "action": decision.action,
                "target_skill_id": decision.target_skill_id,
                "confidence": decision.confidence,
                "risks": decision.risks,
                "usage": getattr(reviewer_client, "last_usage", None),
            },
        }
    ]
    if decision.action == "defer_to_rules":
        return None, diagnostics
    return decision, diagnostics


def skill_similarity(left: Skill, right: Skill) -> float:
    if left.skill_type != right.skill_type:
        return 0.0
    if not _skills_merge_compatible(left, right):
        return 0.0
    left_object = classify_object_from_keys(left.retrieval_keys)
    right_object = classify_object_from_keys(right.retrieval_keys)
    if left_object != right_object:
        return 0.0
    weights = {
        "error_types": 2.0,
        "files": 2.0,
        "target_entries": 2.0,
        "fields": 1.5,
        "solvers": 1.5,
        "matrix_types": 1.0,
        "mesh_features": 1.0,
        "log_patterns": 0.5,
    }
    numerator = 1.0
    denominator = 1.0
    for key, weight in weights.items():
        left_values = _values(left.retrieval_keys, key)
        right_values = _values(right.retrieval_keys, key)
        if not left_values and not right_values:
            continue
        if not left_values or not right_values:
            if key in {"matrix_types", "mesh_features", "log_patterns"}:
                continue
            denominator += weight
            continue
        overlap = _merge_overlap(left_values, right_values, key=key)
        numerator += weight * overlap
        denominator += weight
    return numerator / denominator


def _skills_merge_compatible(left: Skill, right: Skill) -> bool:
    left_scope = scope_level(left) or str(left.retrieval_keys.get("scope_level") or "")
    right_scope = scope_level(right) or str(right.retrieval_keys.get("scope_level") or "")
    if left_scope and right_scope and left_scope != right_scope:
        return False
    if classify_object_from_keys(left.retrieval_keys) != classify_object_from_keys(right.retrieval_keys):
        return False
    left_solvers = _values(left.retrieval_keys, "solvers")
    right_solvers = _values(right.retrieval_keys, "solvers")
    if left_solvers and right_solvers and not (left_solvers & right_solvers):
        return False
    for key in ("error_types", "files", "target_entries"):
        left_values = _values(left.retrieval_keys, key)
        right_values = _values(right.retrieval_keys, key)
        if not left_values or not right_values:
            return False
        if key == "files":
            if not _paths_are_non_expanding(left_values, right_values):
                return False
            continue
        if not left_values <= right_values:
            return False
    for key in ("fields", "solvers"):
        left_values = _values(left.retrieval_keys, key)
        right_values = _values(right.retrieval_keys, key)
        if not left_values and not right_values:
            continue
        if not left_values or not right_values:
            return False
        if not left_values <= right_values:
            return False
    left_required_errors = _values(left.policy, "required_error_types")
    right_required_errors = _values(right.policy, "required_error_types")
    if left_required_errors and right_required_errors and not left_required_errors <= right_required_errors:
        return False
    left_required_tools = _values(left.policy, "required_tools")
    right_required_tools = _values(right.policy, "required_tools")
    if left_required_tools and right_required_tools and not left_required_tools <= right_required_tools:
        return False
    return True


def _values(keys: dict[str, Any], key: str) -> set[str]:
    if key == "files":
        value = keys.get("files", keys.get("affected_files"))
    else:
        value = keys.get(key)
    if value is None:
        return set()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = [str(item) for item in value if item is not None and str(item).strip()]
    else:
        items = [str(value)]
    return {item.replace("\\", "/").strip().strip('"').lower() for item in items}


def _merge_overlap(left_values: set[str], right_values: set[str], *, key: str) -> float:
    if key == "files":
        return _path_overlap(left_values, right_values)
    if key in {"error_types", "target_entries", "fields", "solvers", "matrix_types", "mesh_features", "log_patterns"}:
        return len(left_values & right_values) / min(len(left_values), len(right_values))
    return len(left_values & right_values) / len(left_values | right_values)


def _path_overlap(left_values: set[str], right_values: set[str]) -> float:
    matches = 0
    smaller, larger = (left_values, right_values) if len(left_values) <= len(right_values) else (right_values, left_values)
    for left in smaller:
        if any(left == right or right.startswith(f"{left}/") or left.startswith(f"{right}/") for right in larger):
            matches += 1
    return matches / len(smaller)


def _paths_are_non_expanding(candidate_paths: set[str], active_paths: set[str]) -> bool:
    for candidate_path in candidate_paths:
        if not any(
            candidate_path == active_path or candidate_path.startswith(f"{active_path}/")
            for active_path in active_paths
        ):
            return False
    return True


def _reviewer_decision_from_payload(raw: dict[str, Any]) -> CandidateReviewerDecision:
    action = str(raw.get("action") or "defer_to_rules").strip().lower()
    if action not in {"merge", "promote", "reject", "refine_required", "defer_to_rules"}:
        action = "defer_to_rules"
    confidence_raw = raw.get("confidence")
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw))) if confidence_raw is not None else None
    except (TypeError, ValueError):
        confidence = None
    risks = raw.get("risks", [])
    if isinstance(risks, str):
        risks = [risks]
    elif not isinstance(risks, list):
        risks = []
    return CandidateReviewerDecision(
        action=action,
        target_skill_id=str(raw.get("target_skill_id") or "").strip() or None,
        confidence=confidence,
        reason=str(raw.get("reason") or ""),
        risks=[str(item) for item in risks if item is not None and str(item).strip()],
    )


def _select_reviewer_match(
    target_skill_id: str | None,
    matches: list[tuple[Skill, float]],
    *,
    min_similarity: float,
) -> tuple[Skill, float] | None:
    if not target_skill_id:
        return None
    for skill, score in matches:
        if skill.skill_id == target_skill_id and score >= min_similarity:
            return skill, score
    return None


def _skill_review_payload(skill: Skill) -> dict[str, Any]:
    return {
        "skill_id": skill.skill_id,
        "skill_type": skill.skill_type,
        "intent": skill.intent,
        "object": classify_object_from_keys(skill.retrieval_keys),
        "retrieval_keys": skill.retrieval_keys,
        "policy": skill.policy,
        "preconditions": skill.preconditions,
        "forbidden_actions": skill.forbidden_actions,
        "tool_plan_count": len(skill.tool_plan),
        "validation_protocol": skill.validation_protocol,
    }
