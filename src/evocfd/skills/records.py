from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from evocfd.contracts import MCPAction, Skill
from evocfd.contracts.models import utc_now

from .scope_policy import hard_filters_for_scope, normalize_risk, normalize_scope


@dataclass(frozen=True)
class SkillRecord:
    metadata: dict[str, Any]
    semantic_doc: str
    key: dict[str, Any]
    policy: dict[str, Any]
    mcp: dict[str, Any]
    validation: dict[str, Any]
    review: dict[str, Any]
    score: dict[str, Any]
    history: list[dict[str, Any]] = field(default_factory=list)
    legacy_skill: Skill | None = None


SKILL_RECORD_FILES = (
    "metadata.yaml",
    "skill.md",
    "key.yaml",
    "policy.yaml",
    "mcp.yaml",
    "validation.yaml",
    "review.yaml",
    "score.yaml",
    "history.jsonl",
)


def skill_to_record(skill: Skill, *, status: str = "active") -> SkillRecord:
    now = utc_now().isoformat()
    risk = normalize_risk(
        skill.policy.get("risk"),
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy=skill.policy,
        tool_plan=skill.tool_plan,
    )
    scope = normalize_scope(
        skill.policy.get("scope"),
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy={**skill.policy, "risk": risk},
        tool_plan=skill.tool_plan,
    )
    retrieval_keys = {
        **skill.retrieval_keys,
        "scope_level": skill.retrieval_keys.get("scope_level") or scope["level"],
        "hard_filters": skill.retrieval_keys.get("hard_filters")
        or hard_filters_for_scope(scope, risk, skill_type=skill.skill_type),
    }
    metadata = {
        "skill_id": skill.skill_id,
        "name": _title_from_id(skill.skill_id),
        "skill_type": skill.skill_type,
        "version": "1.0.0",
        "status": status,
        "created_at": now,
        "updated_at": now,
        "created_from": {"source_type": "seed_or_legacy_skill", "trace_ids": []},
        "owner": "human_or_agent",
        "scope": scope,
    }
    semantic_doc = _semantic_doc_from_skill(skill)
    key = {
        "skill_id": skill.skill_id,
        "skill_type": skill.skill_type,
        "retrieval": _normalize_retrieval_keys(retrieval_keys),
        "negative_matches": {
            "error_types": list(skill.policy.get("negative_conditions", [])),
            "log_patterns": [],
        },
    }
    allowed_tools = _allowed_tools_from_skill(skill)
    policy = {
        "skill_mode": skill.policy.get("skill_mode", "guidance"),
        "apply_when": list(skill.preconditions),
        "avoid_when": list(skill.forbidden_actions),
        "required_error_types": list(skill.policy.get("required_error_types", [])),
        "required_tools": list(skill.policy.get("required_tools", [])),
        "allowed_tools": allowed_tools,
        "scope": scope,
        "risk": risk,
        "mechanism": skill.policy.get("mechanism", {}),
        "required_evidence": list(skill.policy.get("required_evidence", [])),
        "anti_conditions": list(skill.policy.get("anti_conditions", [])),
        "fallback": {"if_uncertain": "skip_or_ask", "if_repair_fails": "continue_without_skill"},
    }
    mcp = {
        "allowed_tools": allowed_tools,
        "recommended_sequence": [action.tool_name for action in skill.tool_plan],
        "tool_constraints": {
            "write_openfoam_file": {
                "require_case_relative_path": True,
                "forbidden_prefixes": ["constant/polyMesh/", "polyMesh/"],
            }
        },
    }
    validation = {
        "success_criteria": {"static": [], "execution": []},
        "evidence_required": [
            "triggering_context",
            "mcp_actions",
            "mcp_results",
            "after_validation",
        ],
        "protocol": list(skill.validation_protocol),
    }
    review = {
        "review_status": status,
        "review_required": status != "active",
        "reviewers": [],
        "approval": {"approved": status == "active", "approved_at": now if status == "active" else None, "approved_by": None},
        "blocking_issues": [],
        "review_notes": [],
        "promotion_requirements": [
            "replay_on_source_case_success",
            "no_extra_protected_file_edits",
            "cost_not_worse_than_no_candidate_replay",
        ],
        "promotion_decision": {"status": "approved" if status == "active" else "pending", "basis": []},
    }
    score = {
        "score": {"current": 60, "initial": 60, "max": 100, "min": 0},
        "thresholds": {"refine": 45, "restrict": 25, "retire": 25},
        "counters": {
            "retrieved": 0,
            "adopted": 0,
            "success": 0,
            "failure": 0,
            "policy_rejected": 0,
            "replay_success": 0,
            "replay_failure": 0,
        },
        "last_evaluation": {"trace_id": None, "outcome": None, "score_delta": 0},
    }
    return SkillRecord(
        metadata=metadata,
        semantic_doc=semantic_doc,
        key=key,
        policy=policy,
        mcp=mcp,
        validation=validation,
        review=review,
        score=score,
        history=list(skill.history),
        legacy_skill=skill,
    )


def record_to_skill(record: SkillRecord) -> Skill:
    metadata = record.metadata
    legacy = record.legacy_skill
    policy = _legacy_policy(record.policy, record.key)
    if metadata.get("scope") and not policy.get("scope"):
        policy["scope"] = metadata["scope"]
    if record.policy.get("risk") and not policy.get("risk"):
        policy["risk"] = record.policy["risk"]
    if metadata.get("mechanism") and not policy.get("mechanism"):
        policy["mechanism"] = metadata["mechanism"]
    for policy_key in ("required_evidence", "anti_conditions"):
        if metadata.get(policy_key) and not policy.get(policy_key):
            policy[policy_key] = metadata[policy_key]
    if legacy and legacy.policy.get("skill_mode") and not policy.get("skill_mode"):
        policy["skill_mode"] = legacy.policy["skill_mode"]
    if not policy.get("allowed_tools"):
        policy["allowed_tools"] = list(record.mcp.get("allowed_tools", []))
    return Skill(
        skill_id=str(metadata["skill_id"]),
        skill_type=metadata["skill_type"],
        intent=_intent_from_semantic_doc(record.semantic_doc) if record.semantic_doc.strip() else (legacy.intent if legacy else "Skill guidance."),
        retrieval_keys=_legacy_retrieval_keys(record.key),
        policy=policy,
        tool_plan=_legacy_tool_plan(record.mcp, legacy=legacy),
        forbidden_actions=list(record.policy.get("avoid_when", [])),
        validation_protocol=list(record.validation.get("protocol", [])),
        history=list(record.history),
    )


def write_skill_record(path: Path, record: SkillRecord) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _write_yaml(path / "metadata.yaml", record.metadata)
    (path / "skill.md").write_text(record.semantic_doc, encoding="utf-8")
    _write_yaml(path / "key.yaml", record.key)
    _write_yaml(path / "policy.yaml", record.policy)
    _write_yaml(path / "mcp.yaml", record.mcp)
    _write_yaml(path / "validation.yaml", record.validation)
    _write_yaml(path / "review.yaml", record.review)
    _write_yaml(path / "score.yaml", record.score)
    write_history(path / "history.jsonl", record.history)
    legacy = record.legacy_skill or record_to_skill(record)
    (path / "skill.json").write_text(legacy.model_dump_json(indent=2), encoding="utf-8")
    return path


def read_skill_record(path: Path) -> SkillRecord:
    metadata = _read_yaml(path / "metadata.yaml")
    semantic_doc = (path / "skill.md").read_text(encoding="utf-8")
    history = read_history(path / "history.jsonl")
    legacy = None
    legacy_path = path / "skill.json"
    if legacy_path.is_file():
        legacy = Skill.model_validate(json.loads(legacy_path.read_text(encoding="utf-8")))
        legacy.history = history
    return SkillRecord(
        metadata=metadata,
        semantic_doc=semantic_doc,
        key=_read_yaml(path / "key.yaml"),
        policy=_read_yaml(path / "policy.yaml"),
        mcp=_read_yaml(path / "mcp.yaml"),
        validation=_read_yaml(path / "validation.yaml"),
        review=_read_yaml(path / "review.yaml"),
        score=_read_yaml(path / "score.yaml"),
        history=history,
        legacy_skill=legacy,
    )


def read_history(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            events.append(
                {
                    "type": "history_parse_error",
                    "line_number": line_number,
                    "message": str(exc),
                    "raw_excerpt": line[:200],
                    "ignored": True,
                }
            )
    return events


def write_history(path: Path, history: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in history), encoding="utf-8")


def append_history_event(skill_dir: Path, event: dict[str, Any]) -> None:
    path = skill_dir / "history.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    legacy_path = skill_dir / "skill.json"
    if legacy_path.is_file():
        skill = Skill.model_validate(json.loads(legacy_path.read_text(encoding="utf-8")))
        skill.history = read_history(path)
        legacy_path.write_text(skill.model_dump_json(indent=2), encoding="utf-8")


def _write_yaml(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _read_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _title_from_id(skill_id: str) -> str:
    return skill_id.replace("_", " ").title()


def _semantic_doc_from_skill(skill: Skill) -> str:
    lines = [
        f"# {_title_from_id(skill.skill_id)}",
        "",
        "## Purpose",
        skill.intent,
        "",
        "## Diagnostic Checklist",
        "- Inspect current case evidence before applying the skill.",
        "- Confirm retrieval and policy conditions match the current context.",
        "",
        "## Allowed Modification Scope",
        "- Use only MCP tools allowed by mcp.yaml.",
        "",
        "## Forbidden Actions",
    ]
    lines.extend(f"- {item}" for item in (skill.forbidden_actions or ["Do not edit protected mesh files."]))
    lines.extend(["", "## Validation Requirements"])
    lines.extend(f"- {item}" for item in (skill.validation_protocol or ["Validate after applying MCP actions."]))
    return "\n".join(lines) + "\n"


def _normalize_retrieval_keys(keys: dict[str, Any]) -> dict[str, Any]:
    return {
        "error_types": list(keys.get("error_types", [])),
        "log_patterns": list(keys.get("log_patterns", [])),
        "affected_files": list(keys.get("files", keys.get("affected_files", []))),
        "target_entries": list(keys.get("target_entries", [])),
        "fields": list(keys.get("fields", [])),
        "solvers": list(keys.get("solvers", [])),
        "equation_families": list(keys.get("equation_families", [])),
        "matrix_types": list(keys.get("matrix_types", [])),
        "mesh_features": list(keys.get("mesh_features", keys.get("mesh_conditions", []))),
        "physics_tags": list(keys.get("physics_tags", [])),
        "mesh_conditions": list(keys.get("mesh_conditions", [])),
        "task_tags": list(keys.get("task_tags", [])),
        "scope_level": keys.get("scope_level"),
        "hard_filters": keys.get("hard_filters", {}),
    }


def _allowed_tools_from_skill(skill: Skill) -> list[str]:
    tools = {action.tool_name for action in skill.tool_plan}
    tools.update(skill.policy.get("required_tools", []))
    tools.update(skill.policy.get("allowed_tools", []))
    return sorted(tools)


def _intent_from_semantic_doc(doc: str) -> str:
    lines = [line.strip() for line in doc.splitlines() if line.strip()]
    if "## Purpose" in lines:
        index = lines.index("## Purpose")
        if index + 1 < len(lines):
            return lines[index + 1]
    return lines[0].lstrip("# ").strip() if lines else "Skill guidance."


def _legacy_retrieval_keys(key: dict[str, Any]) -> dict[str, Any]:
    retrieval = key.get("retrieval", {})
    return {
        "error_types": list(retrieval.get("error_types", [])),
        "files": list(retrieval.get("affected_files", [])),
        "target_entries": list(retrieval.get("target_entries", [])),
        "fields": list(retrieval.get("fields", [])),
        "solvers": list(retrieval.get("solvers", [])),
        "log_patterns": list(retrieval.get("log_patterns", [])),
        "equation_families": list(retrieval.get("equation_families", [])),
        "matrix_types": list(retrieval.get("matrix_types", [])),
        "mesh_features": list(retrieval.get("mesh_features", [])),
        "physics_tags": list(retrieval.get("physics_tags", [])),
        "mesh_conditions": list(retrieval.get("mesh_conditions", [])),
        "task_tags": list(retrieval.get("task_tags", [])),
        "scope_level": retrieval.get("scope_level"),
        "hard_filters": retrieval.get("hard_filters", {}),
    }


def _legacy_policy(policy: dict[str, Any], key: dict[str, Any]) -> dict[str, Any]:
    negative = key.get("negative_matches", {})
    return {
        "skill_mode": policy.get("skill_mode"),
        "required_error_types": list(policy.get("required_error_types", [])),
        "required_tools": list(policy.get("required_tools", [])),
        "allowed_tools": list(policy.get("allowed_tools", [])),
        "negative_conditions": list(negative.get("error_types", [])),
        "avoid_when": list(policy.get("avoid_when", [])),
        "apply_when": list(policy.get("apply_when", [])),
        "fallback": policy.get("fallback", {}),
        "automatic_adoption": policy.get("automatic_adoption"),
        "scope": policy.get("scope"),
        "risk": policy.get("risk"),
        "mechanism": policy.get("mechanism"),
        "required_evidence": list(policy.get("required_evidence", [])),
        "anti_conditions": list(policy.get("anti_conditions", [])),
    }


def _legacy_tool_plan(mcp: dict[str, Any], *, legacy: Skill | None = None) -> list[MCPAction]:
    if legacy and legacy.tool_plan:
        return list(legacy.tool_plan)
    actions = []
    for index, tool_name in enumerate(mcp.get("recommended_sequence", [])):
        if not isinstance(tool_name, str) or " " in tool_name:
            continue
        actions.append(
            MCPAction(
                action_id=f"record-template-{index}:{tool_name}",
                tool_name=tool_name,
                arguments={"case_path": "${case_path}"},
            )
        )
    return actions
