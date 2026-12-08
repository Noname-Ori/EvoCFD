from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from evocfd.contracts import SkillProposal

from .scope_policy import hard_filters_for_scope, normalize_risk, normalize_scope, universal_scope_allowed
from .text_hygiene import skill_markdown_hygiene_issues


@dataclass(frozen=True)
class CandidateQualityIssue:
    severity: str
    issue_type: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


DIAGNOSTIC_TOOLS = {"analyze_solver_log", "run_openfoam_solver"}
RUNTIME_GUIDANCE_ONLY_ERRORS = {"floating_point_exception", "solver_timeout_progressing"}
BOUNDED_NUMERICAL_STABILITY_TOOLS = {
    "set_simple_numerical_stabilization",
    "set_field_relaxation_factors",
    "raise_field_relaxation_factors",
    "set_limit_velocity_startup_guard",
    "set_limited_nonorthogonal_schemes",
    "set_transport_solver_fallback",
    "set_internal_field_from_boundary_value",
    "validate_case_static",
}
STRUCTURAL_DICTIONARY_ERRORS = {
    "dictionary_text_encoding_risk",
    "dictionary_redundant_nested_block",
    "dictionary_block_path_literal",
    "dictionary_parse_error",
}
REQUIRED_AGENT_SKILL_MD_SECTIONS = (
    "## Purpose",
    "## Typical Symptoms",
    "## Diagnostic Checklist",
    "## Relevant Files",
    "## Allowed Modification Scope",
    "## Forbidden Actions",
    "## MCP Tool Guidance",
    "## Repair/Setup Plan Requirements",
    "## Validation Requirements",
    "## Evidence And Limits",
)
MOJIBAKE_MARKERS = (
    "\ufffd",  # replacement character
    "\u9225",  # common mojibake marker seen from broken dash/quote decoding
    "\u6183",
    "\u6186",
    "\u6179",
    "\u951b",
    "\u951f",
    "\u00c2",
    "\u00c3",
    "\u9225",
    "\u63b3",
    "\u6a9a",
)

GENERATED_EXTRACTION_METHODS = {
    "skill_evolution_agent",
    "skill_evolution_agent_quality_feedback_revision",
    "rule_based_fast_path",
    "rule_based_fallback",
    "repair_to_setup_migration",
}
HUMAN_MAINTAINED_BASIC_METHODS = {
    "human_seeded",
    "human_seeded_basic_guideline",
    "manual_basic_guideline",
    "basic_guideline",
}


def evaluate_candidate_quality(proposal: SkillProposal) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    issues: list[CandidateQualityIssue] = []
    method = str(proposal.source_evidence.get("extraction_method", "unknown"))
    mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or _infer_mode(proposal))
    retrieval = _retrieval(skill.retrieval_keys)
    plan_tools = [action.tool_name for action in skill.tool_plan]
    allowed_tools = set(skill.policy.get("allowed_tools", []))
    issues.extend(_scope_and_risk_issues(proposal, retrieval, plan_tools))
    issues.extend(_hard_filter_policy_issues(proposal, retrieval, plan_tools))

    for action in skill.tool_plan:
        placeholders = sorted(_unknown_placeholders(action.arguments))
        if placeholders:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="unknown_placeholder",
                    message=f"{action.tool_name} contains placeholders that cannot be resolved during replay.",
                    evidence={"tool_name": action.tool_name, "placeholders": placeholders},
                )
            )
        if action.tool_name in DIAGNOSTIC_TOOLS:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="diagnostic_tool_in_macro_plan",
                    message=f"{action.tool_name} is diagnostic/execution evidence, not a reusable replay modification.",
                    evidence={"tool_name": action.tool_name},
                )
            )
        if allowed_tools and action.tool_name not in allowed_tools:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="tool_plan_not_policy_allowed",
                    message=f"{action.tool_name} appears in tool_plan but not policy.allowed_tools.",
                    evidence={"tool_name": action.tool_name},
                )
            )

    if skill.skill_type == "repair" and mode == "macro_tool_plan":
        if _runtime_failure_requires_guidance(retrieval, proposal) and not _is_bounded_runtime_numerical_macro(
            retrieval,
            plan_tools,
            proposal,
        ):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="runtime_failure_macro_too_risky",
                    message="Runtime numerical/progress failures must become guidance skills unless a separate concrete file inconsistency justifies replay.",
                    evidence={
                        "error_types": retrieval["error_types"],
                        "log_patterns": retrieval["log_patterns"],
                    },
                )
            )
        if not retrieval["error_types"] and not retrieval["log_patterns"]:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="repair_macro_missing_failure_key",
                    message="Repair macro skills must have an error type or log pattern retrieval key.",
                )
            )
        if _modifies_case(plan_tools) and not retrieval["files"]:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="repair_macro_missing_affected_file_key",
                    message="Repair macro skills that modify a case must key on at least one affected file.",
                )
            )

    if skill.skill_type == "setup" and mode == "macro_tool_plan":
        if "setup_openfoam_case" not in retrieval["error_types"] and "setup" not in retrieval["task_tags"]:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="setup_macro_missing_setup_key",
                    message="Setup macro skills must key on setup_openfoam_case or a setup task tag.",
                    evidence={"error_types": retrieval["error_types"], "task_tags": retrieval["task_tags"]},
                )
            )
        if _modifies_case(plan_tools) and not retrieval["files"]:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="setup_macro_missing_affected_file_key",
                    message=(
                        "Setup macro skills that modify a case must key on affected case-relative files. "
                        "Add concrete files from the trace, or convert the skill to guidance if the macro cannot be scoped to concrete files."
                    ),
                )
            )
        if "validate_case_static" not in plan_tools:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="setup_macro_missing_static_validation",
                    message="Setup macro skills must end with or include validate_case_static.",
                    evidence={"plan_tools": plan_tools},
                )
            )

    issues.extend(_retrieval_consistency_issues(retrieval))
    issues.extend(_classification_granularity_issues(proposal, retrieval, plan_tools))
    issues.extend(_atomic_skill_granularity_issues(proposal, retrieval, plan_tools))

    for action in skill.tool_plan:
        if action.tool_name == "create_field_file":
            issues.extend(_field_creation_issues(action.arguments, retrieval=retrieval, proposal=proposal))
        if action.tool_name in {
            "patch_dictionary_block",
            "patch_dictionary_entry",
            "remove_control_dict_functions",
            "remove_dictionary_block",
            "write_openfoam_file",
        }:
            issues.extend(_dictionary_write_issues(action.tool_name, action.arguments, retrieval=retrieval, proposal=proposal))

    semantic_doc = str(proposal.source_evidence.get("semantic_doc") or "")
    for hygiene_issue in skill_markdown_hygiene_issues(semantic_doc):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type=hygiene_issue.issue_type,
                message=hygiene_issue.message,
                evidence={
                    "markers": hygiene_issue.markers[:8],
                    "revision_options": [
                        "Rewrite the entire skill_md using plain ASCII punctuation.",
                        "Replace broken sequences such as \u9225, \u6a9a, \u95b3, \u93ba, \u59be, \xc2, \xc3, and replacement characters.",
                        "Use ASCII '-', \"'\", and '\"'; write 'degree' or 'deg' instead of a degree symbol.",
                    ],
                },
            )
        )
    if method == "skill_evolution_agent":
        missing_sections = [section for section in REQUIRED_AGENT_SKILL_MD_SECTIONS if section not in semantic_doc]
        if missing_sections:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="agent_skill_md_missing_sections",
                    message="Agent-extracted candidates must include the required skill.md sections.",
                    evidence={"missing_sections": missing_sections},
                )
            )
        if mode == "macro_tool_plan" and "Evidence And Limits" not in semantic_doc:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="macro_missing_evidence_limits",
                    message="Macro skills must state the evidence and limits that justify replaying concrete MCP arguments.",
                )
            )
        if mode == "guidance" and _runtime_failure_requires_guidance(retrieval, proposal):
            lower_doc = semantic_doc.lower()
            required_terms = ("diagnostic", "evidence", "validation", "skip")
            missing_terms = [term for term in required_terms if term not in lower_doc]
            if missing_terms:
                issues.append(
                    CandidateQualityIssue(
                        severity="error",
                        issue_type="runtime_guidance_missing_protocol_terms",
                        message="Runtime guidance skills must explicitly describe diagnosis, evidence limits, validation, and skip conditions.",
                        evidence={"missing_terms": missing_terms},
                    )
                )
        if _invented_runtime_threshold(semantic_doc, proposal):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="skill_md_unproven_runtime_threshold",
                    message="skill.md appears to require a runtime numerical threshold not supported by source evidence.",
                    evidence={"threshold_pattern": "continuity < threshold"},
                )
            )

    return issues


def _scope_and_risk_issues(
    proposal: SkillProposal,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    issues: list[CandidateQualityIssue] = []
    risk = normalize_risk(
        skill.policy.get("risk"),
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy=skill.policy,
        tool_plan=skill.tool_plan,
    )
    declared_risk = skill.policy.get("risk") if isinstance(skill.policy.get("risk"), dict) else {}
    declared_scope = skill.policy.get("scope") or proposal.source_evidence.get("scope")
    declared_level = str(declared_scope.get("level")) if isinstance(declared_scope, dict) else ""
    declared_context = declared_scope.get("required_context") if isinstance(declared_scope, dict) else {}
    mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or _infer_mode(proposal))
    semantic_doc = str(proposal.source_evidence.get("semantic_doc") or "")
    policy_modifying_tools = _case_modifying_policy_tools(skill.policy)
    missing_risk_fields = [
        field
        for field in ("level", "mutation_type", "can_modify_case")
        if field not in declared_risk
    ]
    if missing_risk_fields:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="candidate_missing_explicit_risk_metadata",
                message=(
                    "Generated candidates must explicitly declare policy.risk.level, "
                    "policy.risk.mutation_type, and policy.risk.can_modify_case. "
                    "Do not rely on inferred risk defaults."
                ),
                evidence={
                    "missing_fields": missing_risk_fields,
                    "declared_risk": declared_risk,
                    "inferred_risk": risk,
                    "revision_options": [
                        "For pure diagnostic or validation guidance, set can_modify_case=false and mutation_type=diagnostic_guidance or validate_only.",
                        "For any skill that allows write-capable tools or describes edits, set can_modify_case=true and choose an evidence-supported mutation_type.",
                    ],
                },
            )
        )
    if risk.get("can_modify_case") is False and (
        policy_modifying_tools or _modifies_case(plan_tools) or _semantic_doc_claims_case_modification(semantic_doc)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="can_modify_case_false_with_modification_guidance",
                message=(
                    "A skill that allows write-capable tools or gives explicit case modification steps "
                    "must declare risk.can_modify_case=true, even when skill_mode is guidance."
                ),
                evidence={
                    "risk": risk,
                    "policy_modifying_tools": sorted(policy_modifying_tools),
                    "plan_tools": plan_tools,
                },
            )
        )
    if (
        policy_modifying_tools or _modifies_case(plan_tools) or _semantic_doc_claims_case_modification(semantic_doc)
    ) and declared_risk.get("can_modify_case") is not True:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="modifying_skill_requires_explicit_can_modify_case_true",
                message=(
                    "Any generated skill that allows write-capable tools, replays modifying tools, "
                    "or describes case edits must explicitly set policy.risk.can_modify_case=true."
                ),
                evidence={
                    "declared_risk": declared_risk,
                    "policy_modifying_tools": sorted(policy_modifying_tools),
                    "plan_tools": plan_tools,
                },
            )
        )
    issues.extend(
        _mutating_macro_policy_issues(
            proposal,
            retrieval=retrieval,
            plan_tools=plan_tools,
            declared_scope=declared_scope if isinstance(declared_scope, dict) else {},
            declared_risk=declared_risk,
            inferred_risk=risk,
            policy_modifying_tools=policy_modifying_tools,
            semantic_doc=semantic_doc,
            mode=mode,
        )
    )
    if declared_level == "universal" and mode == "macro_tool_plan":
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="universal_macro_tool_plan",
                message="Universal generated skills must be guidance-only; executable macro tool plans encode fixed actions and must use a narrower evidence-supported scope.",
                evidence={"declared_scope": declared_scope, "plan_tools": plan_tools},
            )
        )
    if declared_level == "universal" and _is_generated_skill_candidate(proposal):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="generated_universal_skill_forbidden",
                message=(
                    "System-generated evolved skills must not declare universal scope. "
                    "Global OpenFOAM workflow, syntax, diagnostic, or tool-use lessons belong in the "
                    "human-maintained basic guideline layer; trace-derived skills must be narrowed to "
                    "openfoam_structural, solver_family, physics_family, case_pattern, or exact_signature."
                ),
                evidence={
                    "declared_scope": declared_scope,
                    "extraction_method": proposal.source_evidence.get("extraction_method"),
                    "revision_options": [
                        "If the lesson is truly global, return propose=false with reason basic_guideline_candidate.",
                        "If trace evidence supports reuse only in a narrower context, change scope.level and add concrete overlap keys.",
                    ],
                },
            )
        )
    if declared_level == "universal" and risk.get("can_modify_case"):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="universal_modifying_skill",
                message="Case-modifying generated skills must not declare universal scope; use the narrowest evidence-supported non-universal scope.",
                evidence={"declared_scope": declared_scope, "risk": risk},
            )
        )
    if (
        declared_level == "universal"
        and isinstance(declared_context, dict)
        and (
            declared_context.get("solvers")
            or declared_context.get("physics_tags")
            or declared_context.get("error_types")
        )
        and not _is_tool_contract_skill(skill.retrieval_keys, skill.policy)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="universal_scope_has_specific_context",
                message=(
                    "Universal skills must not carry trace-specific solver, physics, or failure context. "
                    "For pure tool/API guidance, remove source-case solvers/physics/files from structured required_context; "
                    "otherwise narrow the skill to solver_family, physics_family, case_pattern, or exact_signature."
                ),
                evidence={
                    "declared_scope": declared_scope,
                    "revision_options": [
                        "If this is a pure tool/API protocol lesson, keep universal but set required_context solvers/physics_tags/files to empty and keep tool-contract retrieval/task tags only.",
                        "If the solver, physics, file, or error context is required for safe use, change scope.level to a narrower evidence-supported non-universal level.",
                    ],
                },
            )
        )
    if declared_level == "universal" and not universal_scope_allowed(retrieval_keys=skill.retrieval_keys, risk=risk):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="universal_scope_too_risky",
                message="The candidate declared universal scope, but its evidence or risk profile is solver-, physics-, or mutation-specific.",
                evidence={"declared_scope": declared_scope, "risk": risk, "retrieval": retrieval},
            )
        )
    scope = normalize_scope(
        declared_scope,
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy={**skill.policy, "risk": risk},
        tool_plan=skill.tool_plan,
    )
    level = str(scope.get("level") or "")
    if level == "universal":
        if _is_generated_skill_candidate(proposal):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="generated_universal_skill_forbidden",
                    message=(
                        "Normalized scope is universal for a system-generated evolved skill. "
                        "Only human-maintained basic guideline records may occupy the universal layer."
                    ),
                    evidence={
                        "scope": scope,
                        "extraction_method": proposal.source_evidence.get("extraction_method"),
                        "revision_options": [
                            "Return propose=false with reason basic_guideline_candidate for global lessons.",
                            "Narrow the generated skill to an evidence-supported non-universal scope.",
                        ],
                    },
                )
            )
        if mode == "macro_tool_plan":
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="universal_macro_tool_plan",
                    message="Universal skills must be diagnostic, validation, or tool/API guidance and must not replay fixed macro actions.",
                    evidence={"scope": scope, "plan_tools": plan_tools},
                )
            )
        if not universal_scope_allowed(retrieval_keys=skill.retrieval_keys, risk=risk):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="universal_scope_too_risky",
                    message="Universal skills must be low-risk tool/API, syntax, diagnostic, or validation guidance.",
                    evidence={"scope": scope, "risk": risk, "retrieval": retrieval},
                )
            )
        if risk.get("can_modify_case"):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="universal_modifying_skill",
                    message="Case-modifying generated skills must not be universal; use openfoam_structural, solver_family, physics_family, case_pattern, or exact_signature with concrete overlap keys.",
                    evidence={"scope": scope, "risk": risk},
                )
            )
        if skill.skill_type == "repair" and risk.get("can_modify_case"):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="universal_repair_modifies_case",
                    message="Repair skills that modify case files must not be universal; use exact_signature or solver/physics scope.",
                    evidence={"scope": scope, "risk": risk},
                )
            )
    if level == "openfoam_structural" and not (retrieval["files"] or retrieval["target_entries"]):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="structural_scope_missing_file_or_target",
                message="OpenFOAM structural skills must specify concrete files or target entries for overlap checks.",
                evidence={"scope": scope, "retrieval": retrieval},
            )
        )
    if level == "openfoam_structural":
        structural_context = scope.get("required_context") if isinstance(scope.get("required_context"), dict) else {}
        context_solvers = _string_list(structural_context.get("solvers"))
        context_physics = _string_list(structural_context.get("physics_tags"))
        if context_solvers or context_physics or retrieval["solvers"] or retrieval["physics_tags"]:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="structural_scope_has_solver_or_physics_context",
                    message=(
                        "OpenFOAM structural skills must not carry solver or physics required_context/retrieval keys. "
                        "Keep solver/physics details as provenance in Evidence And Limits, or narrow the scope to solver_family, physics_family, case_pattern, or exact_signature."
                    ),
                    evidence={
                        "scope": scope,
                        "retrieval_solvers": retrieval["solvers"],
                        "retrieval_physics_tags": retrieval["physics_tags"],
                        "revision_options": [
                            "For a true structural skill, clear required_context.solvers, required_context.physics_tags, retrieval_keys.solvers, and retrieval_keys.physics_tags.",
                            "If solver or physics is required for safe use, narrow scope.level and require the corresponding hard-filter overlap.",
                        ],
                    },
                )
            )
    if (
        risk.get("level") == "high"
        and skill.policy.get("skill_mode") == "macro_tool_plan"
        and not _is_bounded_runtime_numerical_macro(retrieval, plan_tools, proposal)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="high_risk_macro_requires_guidance",
                message="High-risk skills must be guidance-first and require LLM confirmation before mutation.",
                evidence={"risk": risk, "plan_tools": plan_tools},
            )
        )
    return issues


def _mutating_macro_policy_issues(
    proposal: SkillProposal,
    *,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
    declared_scope: dict[str, Any],
    declared_risk: dict[str, Any],
    inferred_risk: dict[str, Any],
    policy_modifying_tools: set[str],
    semantic_doc: str,
    mode: str,
) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    if mode != "macro_tool_plan":
        return []
    mutating = (
        declared_risk.get("can_modify_case") is True
        or inferred_risk.get("can_modify_case") is True
        or bool(policy_modifying_tools)
        or _modifies_case(plan_tools)
        or _semantic_doc_claims_case_modification(semantic_doc)
    )
    if not mutating:
        return []

    issues: list[CandidateQualityIssue] = []
    hard_filters = skill.retrieval_keys.get("hard_filters")
    hard_filters = hard_filters if isinstance(hard_filters, dict) else {}
    scope_level = str(declared_scope.get("level") or "")
    mutation_type = str(declared_risk.get("mutation_type") or "")

    if declared_risk.get("can_modify_case") is not True:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_requires_explicit_can_modify_case_true",
                message="A mutating macro_tool_plan must explicitly declare policy.risk.can_modify_case=true.",
                evidence={"declared_risk": declared_risk, "inferred_risk": inferred_risk, "plan_tools": plan_tools},
            )
        )
    if mutation_type in {"", "diagnostic_guidance", "validate_only"}:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_requires_mutating_mutation_type",
                message="A mutating macro_tool_plan must declare a non-diagnostic mutation_type supported by the trace.",
                evidence={"declared_risk": declared_risk, "plan_tools": plan_tools},
            )
        )
    if not scope_level or scope_level == "universal":
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_requires_narrow_scope",
                message="A mutating macro_tool_plan must use a concrete non-universal scope.",
                evidence={"declared_scope": declared_scope},
            )
        )
    if not retrieval["files"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_missing_concrete_files",
                message="A mutating macro_tool_plan must key on concrete case-relative files touched by the trace.",
                evidence={"retrieval": retrieval},
            )
        )
    if not retrieval["target_entries"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_missing_target_entries",
                message="A mutating macro_tool_plan must key on concrete target_entries touched by the trace.",
                evidence={"retrieval": retrieval},
            )
        )
    if hard_filters.get("require_file_overlap") is not True:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_missing_file_overlap_filter",
                message="A mutating macro_tool_plan must require file overlap.",
                evidence={"hard_filters": hard_filters, "files": retrieval["files"]},
            )
        )
    if hard_filters.get("require_target_entry_overlap") is not True:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_missing_target_overlap_filter",
                message="A mutating macro_tool_plan must require target-entry overlap.",
                evidence={"hard_filters": hard_filters, "target_entries": retrieval["target_entries"]},
            )
        )
    if retrieval["solvers"] and hard_filters.get("require_solver_overlap") is not True:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_macro_missing_solver_overlap_filter",
                message="A mutating macro_tool_plan with solver-specific evidence must require solver overlap.",
                evidence={"hard_filters": hard_filters, "solvers": retrieval["solvers"]},
            )
        )
    return issues


def _is_generated_skill_candidate(proposal: SkillProposal) -> bool:
    method = str(proposal.source_evidence.get("extraction_method") or "").strip()
    if method in HUMAN_MAINTAINED_BASIC_METHODS:
        return False
    if method in GENERATED_EXTRACTION_METHODS:
        return True
    created_from = proposal.source_evidence.get("created_from")
    if isinstance(created_from, dict):
        source_type = str(created_from.get("source_type") or "").strip()
        if source_type in HUMAN_MAINTAINED_BASIC_METHODS:
            return False
        if source_type in GENERATED_EXTRACTION_METHODS:
            return True
    # Candidate quality checks are for learned/evolved records by default.
    # Unknown provenance must not be enough to enter the global layer.
    return True


def _hard_filter_policy_issues(
    proposal: SkillProposal,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    issues: list[CandidateQualityIssue] = []
    method = str(proposal.source_evidence.get("extraction_method", "unknown"))
    if method != "skill_evolution_agent":
        return issues
    mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or _infer_mode(proposal))
    risk = normalize_risk(
        skill.policy.get("risk"),
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy=skill.policy,
        tool_plan=skill.tool_plan,
    )
    scope = normalize_scope(
        skill.policy.get("scope") or proposal.source_evidence.get("scope"),
        skill_type=skill.skill_type,
        retrieval_keys=skill.retrieval_keys,
        policy={**skill.policy, "risk": risk},
        tool_plan=skill.tool_plan,
    )
    actual = skill.retrieval_keys.get("hard_filters") if isinstance(skill.retrieval_keys.get("hard_filters"), dict) else {}
    expected = hard_filters_for_scope(scope, risk, skill_type=skill.skill_type)
    modifies = risk.get("can_modify_case") or _modifies_case(plan_tools)
    if not modifies:
        return issues
    if retrieval["files"] and expected["require_file_overlap"] and not actual.get("require_file_overlap"):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_skill_missing_file_overlap_filter",
                message="A case-modifying generated skill with concrete files must require file overlap before retrieval/adoption.",
                evidence={"files": retrieval["files"], "scope": scope, "risk": risk, "actual_hard_filters": actual},
            )
        )
    if retrieval["target_entries"] and expected["require_target_entry_overlap"] and not actual.get("require_target_entry_overlap"):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_skill_missing_target_overlap_filter",
                message="A case-modifying generated skill with concrete target_entries must require target-entry overlap.",
                evidence={
                    "target_entries": retrieval["target_entries"],
                    "scope": scope,
                    "risk": risk,
                    "actual_hard_filters": actual,
                },
            )
        )
    if actual.get("require_target_entry_overlap") and not retrieval["target_entries"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="target_overlap_filter_without_target_entries",
                message="A generated skill must not require target-entry overlap unless retrieval_keys.target_entries contains concrete dictionary paths, field paths, or entries.",
                evidence={
                    "scope": scope,
                    "risk": risk,
                    "actual_hard_filters": actual,
                    "retrieval": retrieval,
                },
            )
        )
    if retrieval["solvers"] and expected["require_solver_overlap"] and not actual.get("require_solver_overlap"):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="mutating_skill_missing_solver_overlap_filter",
                message="A case-modifying generated skill with solver-specific evidence must require solver overlap.",
                evidence={"solvers": retrieval["solvers"], "scope": scope, "risk": risk, "actual_hard_filters": actual},
            )
        )
    if actual.get("require_solver_overlap") and not retrieval["solvers"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="solver_overlap_filter_without_solvers",
                message="A generated skill must not require solver overlap unless retrieval_keys.solvers contains concrete solver names.",
                evidence={
                    "scope": scope,
                    "risk": risk,
                    "actual_hard_filters": actual,
                    "retrieval": retrieval,
                },
            )
        )
    semantic_doc = str(proposal.source_evidence.get("semantic_doc") or "")
    if (
        mode == "guidance"
        and _semantic_doc_claims_bulk_field_scope(semantic_doc)
        and len(retrieval["files"]) <= 1
        and not _is_case_level_boundary_reconciliation(proposal, retrieval, plan_tools)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="skill_doc_scope_exceeds_retrieval_keys",
                message="skill.md describes a broad 0/* or multi-field operation, but retrieval keys name at most one concrete file.",
                evidence={"files": retrieval["files"]},
            )
        )
    return issues


def _retrieval_consistency_issues(retrieval: dict[str, list[str]]) -> list[CandidateQualityIssue]:
    issues: list[CandidateQualityIssue] = []
    files_text = " ".join(retrieval["files"]).lower()
    tag_text = " ".join(retrieval["task_tags"] + retrieval["physics_tags"] + retrieval["mesh_conditions"]).lower()
    conflicts = [
        ("system/fvschemes", "fvsolution"),
        ("system/fvsolution", "fvschemes"),
        ("system/controldict", "fvschemes"),
        ("system/controldict", "fvsolution"),
    ]
    for file_marker, conflicting_tag in conflicts:
        if file_marker in files_text and conflicting_tag in tag_text:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="retrieval_topic_conflict",
                    message="Retrieval tags conflict with the affected OpenFOAM file family.",
                    evidence={"file_marker": file_marker, "conflicting_tag": conflicting_tag, "task_tags": retrieval["task_tags"]},
                )
            )
    return issues


def _semantic_doc_claims_bulk_field_scope(text: str) -> bool:
    lowered = text.lower()
    patterns = (
        r"\ball\s+`?0/\*`?",
        r"\bmultiple\s+`?0/\*`?",
        r"\ball\s+affected\s+`?0/",
        r"\ball\s+field\s+files",
        r"\bmultiple\s+field\s+files",
        r"\bacross\s+many\s+fields",
    )
    return any(re.search(pattern, lowered) for pattern in patterns)


def _is_tool_contract_skill(retrieval_keys: dict[str, Any], policy: dict[str, Any]) -> bool:
    text = " ".join(
        _string_list(retrieval_keys.get("error_types"))
        + _string_list(retrieval_keys.get("log_patterns"))
        + _string_list(policy.get("allowed_tools"))
        + _string_list(policy.get("required_tools"))
        + _string_list(retrieval_keys.get("task_tags"))
    ).lower()
    return "invalid_request" in text or "must be a mapping" in text or "tool_api_contract" in text


def _runtime_failure_requires_guidance(retrieval: dict[str, list[str]], proposal: SkillProposal) -> bool:
    error_types = set(retrieval["error_types"])
    if error_types & RUNTIME_GUIDANCE_ONLY_ERRORS:
        return True
    evidence_text = " ".join(
        [
            " ".join(retrieval["log_patterns"]),
            str(proposal.source_evidence.get("semantic_doc") or ""),
            str(proposal.source_evidence.get("agent_reason") or ""),
            str(proposal.source_evidence.get("normalized_evidence_keys") or ""),
        ]
    ).lower()
    if "sigfpe" in evidence_text or "floating point exception" in evidence_text:
        return True
    if "nan" in evidence_text and ("wrong_token_type" in error_types or "foam_fatal_error" in error_types):
        return True
    if "timeout" in evidence_text and "progressing" in evidence_text:
        return True
    return False


def _is_bounded_runtime_numerical_macro(
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
    proposal: SkillProposal,
) -> bool:
    if not plan_tools:
        return False
    if not set(plan_tools).issubset(BOUNDED_NUMERICAL_STABILITY_TOOLS):
        return False
    bounded_tools = {
        "set_internal_field_from_boundary_value",
    } & set(plan_tools)
    if not bounded_tools:
        return False
    evidence_text = " ".join(
        [
            " ".join(retrieval["mesh_features"]),
            " ".join(retrieval["mesh_conditions"]),
            " ".join(retrieval["target_entries"]),
            " ".join(retrieval["task_tags"]),
            str(proposal.source_evidence.get("semantic_doc") or ""),
            str(proposal.source_evidence.get("mechanism") or ""),
        ]
    ).lower()
    files = {item.replace("\\", "/") for item in retrieval["files"]}
    if "set_internal_field_from_boundary_value" in bounded_tools:
        if "inlet_velocity_initial_jump" not in evidence_text and "startup_field_initialization" not in evidence_text:
            return False
        return any(item.startswith("0/") for item in files)
    return False


def has_blocking_quality_issue(issues: list[CandidateQualityIssue]) -> bool:
    return any(issue.severity == "error" for issue in issues)


def quality_issues_to_diagnostics(issues: list[CandidateQualityIssue]) -> list[dict[str, Any]]:
    return [
        {
            "type": "candidate_quality_gate",
            "severity": issue.severity,
            "issue_type": issue.issue_type,
            "message": issue.message,
            "evidence": issue.evidence,
        }
        for issue in issues
    ]


def _infer_mode(proposal: SkillProposal) -> str:
    return "macro_tool_plan" if proposal.candidate_skill.tool_plan else "guidance"


def _retrieval(keys: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "error_types": _string_list(keys.get("error_types")),
        "files": _string_list(keys.get("files", keys.get("affected_files"))),
        "target_entries": _string_list(keys.get("target_entries")),
        "fields": _string_list(keys.get("fields")),
        "log_patterns": _string_list(keys.get("log_patterns")),
        "solvers": _string_list(keys.get("solvers")),
        "equation_families": _string_list(keys.get("equation_families")),
        "matrix_types": _string_list(keys.get("matrix_types")),
        "mesh_features": _string_list(keys.get("mesh_features")),
        "physics_tags": _string_list(keys.get("physics_tags")),
        "task_tags": _string_list(keys.get("task_tags")),
        "mesh_conditions": _string_list(keys.get("mesh_conditions")),
    }


def _classification_granularity_issues(
    proposal: SkillProposal,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    issues: list[CandidateQualityIssue] = []
    mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or _infer_mode(proposal))
    files = {item.replace("\\", "/") for item in retrieval["files"]}
    modifies = _modifies_case(plan_tools) or mode == "guidance"

    if skill.skill_type != "repair":
        return issues

    if "system/fvSolution" in files:
        structural_dictionary_repair = _is_structural_dictionary_repair(retrieval)
        if not retrieval["target_entries"] and not structural_dictionary_repair:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="fvsolution_skill_missing_target_entries",
                    message="system/fvSolution repair skills must specify target_entries such as solvers/p, solvers/U, or solvers/T.",
                    evidence={"files": retrieval["files"]},
                )
            )
        if not structural_dictionary_repair and not (
            retrieval["fields"] or retrieval["equation_families"] or retrieval["matrix_types"]
        ):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="fvsolution_skill_missing_field_or_equation_family",
                    message="system/fvSolution repair skills must specify fields, equation_families, or matrix_types.",
                    evidence={
                        "fields": retrieval["fields"],
                        "equation_families": retrieval["equation_families"],
                        "matrix_types": retrieval["matrix_types"],
                    },
                )
            )
        if modifies and "missing_fvsolution_entry" in retrieval["error_types"] and len(retrieval["target_entries"]) > 3:
            issues.append(
                CandidateQualityIssue(
                    severity="warning",
                    issue_type="fvsolution_skill_many_target_entries",
                    message="A missing fvSolution entry skill with many target entries may be too broad and should usually be split.",
                    evidence={"target_entries": retrieval["target_entries"]},
                )
            )
        if structural_dictionary_repair and not (set(retrieval["error_types"]) & STRUCTURAL_DICTIONARY_ERRORS):
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="structural_dictionary_skill_missing_error_type",
                    message="Structural dictionary repair skills must include the concrete static finding or parser error type.",
                    evidence={"error_types": retrieval["error_types"], "task_tags": retrieval["task_tags"]},
                )
            )

    if "system/fvSchemes" in files and modifies and not retrieval["target_entries"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="fvschemes_skill_missing_target_entries",
                message="system/fvSchemes repair skills must specify the scheme block or entry in target_entries.",
                evidence={"files": retrieval["files"]},
            )
        )

    field_files = [item for item in files if item.startswith("0/")]
    if field_files and modifies and not retrieval["fields"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="field_skill_missing_fields",
                message="0/ field repair skills must specify fields.",
                evidence={"files": sorted(field_files)},
            )
        )

    return issues


def _is_structural_dictionary_repair(retrieval: dict[str, list[str]]) -> bool:
    error_types = set(retrieval["error_types"])
    task_tags = {item.lower() for item in retrieval["task_tags"]}
    return bool(error_types & STRUCTURAL_DICTIONARY_ERRORS) or "structural_dictionary_repair" in task_tags


def _atomic_skill_granularity_issues(
    proposal: SkillProposal,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
) -> list[CandidateQualityIssue]:
    skill = proposal.candidate_skill
    issues: list[CandidateQualityIssue] = []
    if skill.skill_type not in {"setup", "repair"}:
        return issues
    policy = skill.policy if isinstance(skill.policy, dict) else {}
    method = str(proposal.source_evidence.get("extraction_method", "unknown"))
    if method != "skill_evolution_agent":
        return issues
    mode = str(proposal.source_evidence.get("skill_mode") or skill.policy.get("skill_mode") or _infer_mode(proposal))
    modifies = _modifies_case(plan_tools) or mode == "guidance"
    if not modifies:
        return issues
    if _is_bounded_runtime_numerical_macro(retrieval, plan_tools, proposal):
        return issues

    mechanism = proposal.source_evidence.get("mechanism") or policy.get("mechanism")
    mechanism = mechanism if isinstance(mechanism, dict) else {}
    missing_mechanism_fields = [
        key
        for key in ("operation_kind", "primary_target_entry", "failure_signature")
        if not mechanism.get(key)
    ]
    if missing_mechanism_fields and not proposal.proposal_id.startswith("active-quality:"):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="atomic_skill_missing_mechanism_signature",
                message="Agent-generated skills must declare operation_kind, primary_target_entry, and failure_signature.",
                evidence={"missing": missing_mechanism_fields},
            )
        )

    files = [item.replace("\\", "/") for item in retrieval["files"]]
    case_level_boundary_reconciliation = _is_case_level_boundary_reconciliation(proposal, retrieval, plan_tools)
    if len(set(files)) > 1 and not case_level_boundary_reconciliation:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="atomic_skill_multiple_primary_files",
                message=(
                    "A generated mutating skill must focus on one primary file. "
                    "Revise by selecting one concrete representative file from the trace, or convert the lesson to guidance with an empty tool_plan."
                ),
                evidence={
                    "files": sorted(set(files)),
                    "revision_options": [
                        "Choose exactly one affected file and remove the other files/fields from retrieval_keys and required_context.",
                        "Convert to guidance-only if the reusable lesson is a diagnostic protocol spanning many files.",
                    ],
                },
            )
        )

    target_entries = _normalized_target_entries(retrieval["target_entries"])
    if len(target_entries) > 1 and not _is_allowed_atomic_entry_group(target_entries, retrieval):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="atomic_skill_multiple_independent_target_entries",
                message="A generated skill must not bundle independent dictionary entries or fields; split each operation into a separate skill.",
                evidence={"target_entries": sorted(target_entries)},
            )
        )

    fields = {item.lower() for item in retrieval["fields"]}
    if len(fields) > 1 and not (
        case_level_boundary_reconciliation or _is_allowed_multi_field_group(fields, target_entries, retrieval)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="atomic_skill_multiple_independent_fields",
                message=(
                    "A generated mutating skill must not bundle independent fields. "
                    "Revise by choosing one concrete field/file, or convert to guidance that instructs the agent to inspect fields and generate separate edits."
                ),
                evidence={
                    "fields": sorted(fields),
                    "revision_options": [
                        "Choose exactly one field from the source trace and make the retrieval keys, mechanism, tool_plan, and skill.md field-specific.",
                        "Use guidance mode with no tool_plan when the lesson is about how to diagnose many fields rather than one replayable edit.",
                    ],
                },
            )
        )

    error_types = {item.lower() for item in retrieval["error_types"]}
    if len(error_types) > 1 and not _is_allowed_error_alias_group(error_types):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="atomic_skill_multiple_failure_types",
                message="A generated skill must focus on one failure type; use multiple error_types only for aliases of the same signature.",
                evidence={"error_types": sorted(error_types)},
            )
        )
    return issues


def _normalized_target_entries(entries: list[str]) -> set[str]:
    normalized = {item.replace("\\", "/").strip().strip('"').lower() for item in entries if item.strip()}
    return {
        entry
        for entry in normalized
        if not any(other != entry and other.startswith(f"{entry}/") for other in normalized)
    }


def _is_allowed_atomic_entry_group(entries: set[str], retrieval: dict[str, list[str]]) -> bool:
    if entries <= {"pimple/prefcell", "pimple/prefvalue"}:
        return True
    if entries <= {"simple/prefcell", "simple/prefvalue"}:
        return True
    if entries <= {"piso/prefcell", "piso/prefvalue"}:
        return True
    if _is_structural_dictionary_repair(retrieval):
        top_blocks = {entry.split("/", 1)[0] for entry in entries}
        return len(top_blocks) == 1 and len(entries) <= 2
    return False


def _is_allowed_multi_field_group(
    fields: set[str],
    target_entries: set[str],
    retrieval: dict[str, list[str]],
) -> bool:
    if target_entries <= {"pimple/prefcell", "pimple/prefvalue"}:
        return True
    return False


def _case_modifying_policy_tools(policy: dict[str, Any]) -> set[str]:
    tools = set(_string_list(policy.get("allowed_tools"))) | set(_string_list(policy.get("required_tools")))
    return tools & _case_modifying_tool_names()


def _semantic_doc_claims_case_modification(text: str) -> bool:
    lower = text.lower()
    if any(tool in lower for tool in _case_modifying_tool_names()):
        return True
    patterns = [
        r"\bpatch\b.*\b(system/|constant/|0/|boundaryfield|application|entry|file)",
        r"\bwrite\b.*\b(system/|constant/|0/|file|entry)",
        r"\bcreate\b.*\b(field|file|constant/|0/)",
        r"\b(set|replace|insert|remove|change)\b.*\b(entry|block|field|boundaryfield|controldict|fvschemes|fvsolution)",
        r"\badd\b.*\b(missing )?(patch|patches|boundary)",
    ]
    return any(re.search(pattern, lower) for pattern in patterns)


def _case_modifying_tool_names() -> set[str]:
    return {
        "write_openfoam_file",
        "patch_dictionary_entry",
        "patch_dictionary_block",
        "patch_boundary_field",
        "remove_boundary_patch_entry",
        "remove_control_dict_functions",
        "remove_dictionary_block",
        "reconcile_boundary_fields",
        "create_field_file",
        "set_internal_field_from_boundary_value",
        "set_field_relaxation_factors",
        "raise_field_relaxation_factors",
        "set_limit_velocity_startup_guard",
        "set_simple_numerical_stabilization",
        "set_limited_nonorthogonal_schemes",
        "set_transport_solver_fallback",
    }


def _is_case_level_boundary_reconciliation(
    proposal: SkillProposal,
    retrieval: dict[str, list[str]],
    plan_tools: list[str],
) -> bool:
    """Allow the one safe multi-field case repair: 0/* boundaryField mesh coverage."""
    skill = proposal.candidate_skill
    policy = skill.policy if isinstance(skill.policy, dict) else {}
    risk = policy.get("risk") if isinstance(policy.get("risk"), dict) else {}
    scope = policy.get("scope") if isinstance(policy.get("scope"), dict) else {}
    mechanism = proposal.source_evidence.get("mechanism") or policy.get("mechanism")
    mechanism = mechanism if isinstance(mechanism, dict) else {}

    files = {item.replace("\\", "/").strip() for item in retrieval["files"] if item.strip()}
    target_entries = _normalized_target_entries(retrieval["target_entries"])
    operation_kind = str(mechanism.get("operation_kind", "")).strip().lower()
    primary_target = str(mechanism.get("primary_target_entry", "")).replace("\\", "/").strip().lower()
    tool_set = set(plan_tools)
    tool_set.update(str(tool) for tool in policy.get("allowed_tools", []) if tool)
    tool_set.update(str(tool) for tool in policy.get("required_tools", []) if tool)
    hard_filters = skill.retrieval_keys.get("hard_filters")
    hard_filters = hard_filters if isinstance(hard_filters, dict) else {}

    if len(files) < 2 or not all(_is_zero_field_file(path) for path in files):
        return False
    if target_entries != {"boundaryfield"}:
        return False
    if "reconcile_boundary_fields" not in tool_set:
        return False
    if operation_kind not in {"reconcile_boundary", "add_missing_structure", "patch_dictionary_entry"}:
        return False
    if primary_target and primary_target not in {"boundaryfield", "0/*/boundaryfield"}:
        return False
    if scope.get("level") != "openfoam_structural":
        return False
    if risk.get("can_modify_case") is not True:
        return False
    if risk.get("mutation_type") not in {"add_missing_structure", "patch_dictionary_entry", "reconcile_boundary"}:
        return False
    if hard_filters.get("require_file_overlap") is not True:
        return False
    if hard_filters.get("require_target_entry_overlap") is not True:
        return False
    return True


def _is_zero_field_file(path: str) -> bool:
    normalized = path.replace("\\", "/").strip()
    if not normalized.startswith("0/"):
        return False
    tail = normalized[2:]
    return bool(tail) and "/" not in tail and ":" not in tail


def _is_allowed_error_alias_group(error_types: set[str]) -> bool:
    alias_groups = [
        {"dictionary_parse_error", "missing_dictionary_entry", "missing_fvsolution_entry"},
        {"foam_fatal_error", "dictionary_parse_error"},
        {"numerical_instability", "floating_point_exception"},
    ]
    return any(error_types <= group for group in alias_groups)


def _field_creation_issues(
    arguments: dict[str, Any],
    *,
    retrieval: dict[str, list[str]],
    proposal: SkillProposal,
) -> list[CandidateQualityIssue]:
    issues: list[CandidateQualityIssue] = []
    field_name = str(arguments.get("field_name", "")).strip()
    expected_file = f"0/{field_name}" if field_name else ""
    boundary_field = arguments.get("boundary_field", {})
    boundary_patches = sorted(str(key) for key in boundary_field) if isinstance(boundary_field, dict) else []
    semantic_doc = str(proposal.source_evidence.get("semantic_doc") or "")
    method = str(proposal.source_evidence.get("extraction_method", "unknown"))
    evidence_text = " ".join(
        [
            semantic_doc,
            " ".join(retrieval["mesh_conditions"]),
            " ".join(proposal.candidate_skill.policy.get("apply_when", [])),
            " ".join(proposal.candidate_skill.policy.get("avoid_when", [])),
        ]
    ).lower()

    if expected_file and expected_file not in retrieval["files"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="field_creation_missing_file_key",
                message=f"create_field_file for {field_name} must have {expected_file} in retrieval keys.",
                evidence={"field_name": field_name, "expected_file": expected_file, "files": retrieval["files"]},
            )
        )
    if len(boundary_patches) >= 3 and not retrieval["mesh_conditions"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="field_creation_missing_mesh_signature",
                message="Field creation with multiple concrete patches requires a mesh_conditions signature.",
                evidence={"boundary_patches": boundary_patches},
            )
        )
    if len(boundary_patches) >= 3 and not any(patch.lower() in evidence_text for patch in boundary_patches[:3]):
        issues.append(
            CandidateQualityIssue(
                severity="warning",
                issue_type="field_creation_patch_names_not_discussed",
                message="Concrete boundary patch names should be discussed in apply_when, mesh_conditions, or skill.md limits.",
                evidence={"boundary_patches": boundary_patches},
            )
        )
    if (
        method == "skill_evolution_agent"
        and _contains_nonzero_vector_or_number(arguments.get("internal_field"))
        and not _has_limits_text(semantic_doc)
    ):
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="hardcoded_physical_value_without_limits",
                message="Hardcoded non-zero physical values require explicit Evidence And Limits text.",
                evidence={"internal_field": arguments.get("internal_field")},
            )
        )
    return issues


def _dictionary_write_issues(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    retrieval: dict[str, list[str]],
    proposal: SkillProposal,
) -> list[CandidateQualityIssue]:
    issues: list[CandidateQualityIssue] = []
    mode = str(proposal.source_evidence.get("skill_mode") or proposal.candidate_skill.policy.get("skill_mode") or "")
    if mode != "macro_tool_plan":
        return issues
    relative_path = str(arguments.get("relative_path") or "").strip()
    required_errors = set(proposal.candidate_skill.policy.get("required_error_types", []))
    if relative_path == "system/controlDict" and "include_file_missing" in required_errors:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="control_dict_include_macro_too_risky",
                message="Missing include repairs in system/controlDict must be guidance skills unless a non-destructive exact template is proven.",
                evidence={"relative_path": relative_path, "required_error_types": sorted(required_errors)},
            )
        )
    if relative_path and relative_path not in retrieval["files"]:
        issues.append(
            CandidateQualityIssue(
                severity="error",
                issue_type="dictionary_macro_missing_file_key",
                message=f"{tool_name} macro for {relative_path} must include the file in retrieval keys.",
                evidence={"relative_path": relative_path, "files": retrieval["files"]},
            )
        )
    if tool_name in {"patch_dictionary_block", "remove_dictionary_block"}:
        block_name = str(arguments.get("block_name") or "").strip()
        block_body = str(arguments.get("block_body") or "").strip()
        evidence_text = " ".join(
            [
                str(proposal.source_evidence.get("semantic_doc") or ""),
                " ".join(retrieval["log_patterns"]),
                " ".join(retrieval["task_tags"]),
                " ".join(proposal.candidate_skill.policy.get("apply_when", [])),
            ]
        ).lower()
        if not block_name:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="dictionary_macro_missing_block_name",
                    message="patch_dictionary_block macro must specify block_name.",
                )
            )
        elif block_name.lower() not in evidence_text:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="dictionary_macro_block_not_grounded",
                    message="patch_dictionary_block macro block_name must be grounded in logs, policy, task tags, or skill.md.",
                    evidence={"block_name": block_name},
                )
            )
        if tool_name == "patch_dictionary_block" and not block_body:
            issues.append(
                CandidateQualityIssue(
                    severity="error",
                    issue_type="dictionary_macro_empty_block_body",
                    message="patch_dictionary_block macro must not have an empty block_body.",
                    evidence={"block_name": block_name},
                )
            )
    return issues


def _unknown_placeholders(value: Any) -> set[str]:
    if isinstance(value, str):
        return {item for item in re.findall(r"\$\{([^}]+)\}", value) if item != "case_path"}
    if isinstance(value, list):
        found: set[str] = set()
        for item in value:
            found.update(_unknown_placeholders(item))
        return found
    if isinstance(value, dict):
        found: set[str] = set()
        for item in value.values():
            found.update(_unknown_placeholders(item))
        return found
    return set()


def _contains_nonzero_vector_or_number(value: Any) -> bool:
    text = str(value or "")
    numbers = []
    for match in re.findall(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text):
        try:
            numbers.append(float(match))
        except ValueError:
            pass
    return any(abs(item) > 1e-12 for item in numbers)


def _has_limits_text(text: str) -> bool:
    lower = text.lower()
    return "evidence and limits" in lower and any(word in lower for word in ("limit", "hardcoded", "assumed", "only when"))


def _mojibake_hits(text: str) -> list[str]:
    extra_markers = {"\u9225", "\u6178", "\u617a"}
    return sorted({marker for marker in (*MOJIBAKE_MARKERS, *extra_markers) if marker and marker in text})


def _invented_runtime_threshold(text: str, proposal: SkillProposal) -> bool:
    lower = text.lower()
    if "continuity" not in lower:
        return False
    threshold_claim = re.search(r"(?:<|less than|below)\s*1e-\d+", lower)
    if not threshold_claim:
        return False
    evidence_text = " ".join(
        [
            str(proposal.source_evidence.get("mechanism") or ""),
            str(proposal.source_evidence.get("agent_reason") or ""),
            str(proposal.source_evidence.get("normalized_evidence_keys") or ""),
        ]
    ).lower()
    return threshold_claim.group(0) not in evidence_text


def _modifies_case(plan_tools: list[str]) -> bool:
    return bool(set(plan_tools) & _case_modifying_tool_names())


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return [str(value)]
