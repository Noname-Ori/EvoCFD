from __future__ import annotations

import re
from fnmatch import fnmatchcase
from dataclasses import dataclass, field

from evocfd.contracts import FailureSignature, Skill

from .scope_policy import risk_profile, scope_level


@dataclass(frozen=True)
class RetrievedSkill:
    skill: Skill
    score: float
    matched_evidence: list[str] = field(default_factory=list)
    risk_flags: list[str] = field(default_factory=list)


GENERIC_ERROR_TYPES = {"floating_point_exception", "foam_fatal_error"}


def retrieve_skills(
    signature: FailureSignature,
    skills: list[Skill],
    *,
    min_score: float = 1.0,
) -> list[RetrievedSkill]:
    retrieved: list[RetrievedSkill] = []
    for skill in skills:
        if skill.policy.get("automatic_adoption") == "disabled_until_review":
            continue
        if _is_evolved_universal_skill(skill):
            continue
        score, evidence, risks = _score_skill(signature, skill)
        if score >= min_score:
            retrieved.append(RetrievedSkill(skill=skill, score=score, matched_evidence=evidence, risk_flags=risks))
    return sorted(retrieved, key=lambda item: item.score, reverse=True)


def retrieve_companion_skills(
    signature: FailureSignature,
    skills: list[Skill],
    *,
    exclude_skill_ids: set[str] | None = None,
    min_score: float = 3.0,
) -> list[RetrievedSkill]:
    """Retrieve context-only skills that are relevant but not directly adoptable.

    These skills are used as preventive guidance for the LLM. They must have
    strong non-error evidence and are not eligible for adoption or scoring.
    """

    excluded = exclude_skill_ids or set()
    retrieved: list[RetrievedSkill] = []
    for skill in skills:
        if skill.skill_id in excluded or skill.skill_type != "repair":
            continue
        if skill.policy.get("automatic_adoption") == "disabled_until_review":
            continue
        if _is_evolved_universal_skill(skill):
            continue
        if skill.policy.get("skill_mode") == "macro_tool_plan":
            continue
        score, evidence, risks = _score_skill(signature, skill, allow_error_mismatch_context=True)
        if score < min_score or "weak_retrieval_without_error_or_log_match" not in risks:
            continue
        if not _has_context_companion_evidence(evidence):
            continue
        retrieved.append(
            RetrievedSkill(
                skill=skill,
                score=score,
                matched_evidence=evidence,
                risk_flags=[*risks, "context_only_preventive"],
            )
        )
    return sorted(retrieved, key=lambda item: item.score, reverse=True)


def _score_skill(
    signature: FailureSignature,
    skill: Skill,
    *,
    allow_error_mismatch_context: bool = False,
) -> tuple[float, list[str], list[str]]:
    keys = skill.retrieval_keys
    level = scope_level(skill) or str(keys.get("scope_level") or "")
    risk = risk_profile(skill)
    score = 0.0
    evidence: list[str] = []
    risks: list[str] = []
    signature_text = _signature_text(signature)
    key_solvers = set(keys.get("solvers", []))
    if signature.solver and key_solvers and signature.solver not in key_solvers and level != "universal":
        risks.append(f"solver_mismatch:{signature.solver}")
        return 0.0, evidence, risks
    if level == "universal":
        risks.append("scope:universal")
        score -= 0.25
    elif level == "openfoam_structural":
        risks.append("scope:openfoam_structural")
    elif level:
        risks.append(f"scope:{level}")
    if risk.get("requires_llm_confirmation"):
        risks.append("risk_requires_llm_confirmation")

    error_types = set(keys.get("error_types", []))
    error_type_matched = False
    if signature.error_type in error_types:
        error_type_matched = True
        weight = 0.25 if signature.error_type in GENERIC_ERROR_TYPES else 2.0
        score += weight
        evidence.append(f"error_type:{signature.error_type}")
        if signature.error_type in GENERIC_ERROR_TYPES:
            risks.append(f"generic_error_type:{signature.error_type}")
        if _alpha_zero_fpe_context_matches(signature, skill):
            score += 2.25
            evidence.append("specific_context:alpha_zero_phase_fraction_fpe")
    elif _extra_boundary_patches_can_use_mismatch_skill(signature, error_types):
        error_type_matched = True
        score += 2.25
        evidence.append("error_type:boundary_field_inconsistent:extra_patches")
        evidence.append("compatible_error_type:boundary_patch_type_mismatch")
    elif _sutherland_transport_entry_context_matches(signature, skill):
        error_type_matched = True
        score += 2.0
        evidence.append("error_type:thermophysical_sutherland_transport_entry_missing:compatible_log")

    key_files = {_normalize_case_file_signal(str(item)) for item in keys.get("files", [])}
    mentioned = {_normalize_case_file_signal(str(item)) for item in signature.mentioned_files}
    file_hits = sorted(_file_pattern_hits(key_files, mentioned))
    signature_text_file_hits = sorted(item for item in key_files if item and item.lower() in signature_text)
    repair_file_overlap_missing = bool(
        skill.skill_type == "repair" and key_files and not file_hits and not signature_text_file_hits
    )
    if repair_file_overlap_missing:
        risks.append("repair_file_overlap_missing")
    if file_hits:
        score += 1.5 * len(file_hits)
        evidence.extend(f"file:{item}" for item in file_hits)
    elif signature_text_file_hits:
        score += 1.5 * len(signature_text_file_hits)
        evidence.extend(f"file:{item}" for item in signature_text_file_hits)

    if signature.solver and signature.solver in key_solvers:
        score += 1.0
        evidence.append(f"solver:{signature.solver}")

    for entry in sorted(str(item) for item in keys.get("target_entries", []) if item):
        if _entry_matches(entry, signature_text):
            score += 1.25
            evidence.append(f"target_entry:{entry}")

    for field in sorted(str(item) for item in keys.get("fields", []) if item):
        if _field_matches(field, signature_text):
            score += 0.75
            evidence.append(f"field:{field}")

    for equation_family in sorted(str(item) for item in keys.get("equation_families", []) if item):
        if _token_matches(equation_family, signature_text):
            score += 0.75
            evidence.append(f"equation_family:{equation_family}")

    for matrix_type in sorted(str(item) for item in keys.get("matrix_types", []) if item):
        if matrix_type.lower() in signature_text:
            score += 0.75
            evidence.append(f"matrix_type:{matrix_type}")

    for mesh_feature in sorted(str(item) for item in keys.get("mesh_features", []) if item):
        if mesh_feature.lower().replace("_", "") in signature_text.replace("_", ""):
            score += 0.75
            evidence.append(f"mesh_feature:{mesh_feature}")

    signature_physics = {str(item).lower() for item in signature.physics_tags}
    for physics_tag in sorted(str(item) for item in keys.get("physics_tags", []) if item):
        if physics_tag.lower() in signature_physics or _token_matches(physics_tag, signature_text):
            score += 0.75
            evidence.append(f"physics_tag:{physics_tag}")

    key_patterns = [str(item).lower() for item in keys.get("log_patterns", [])]
    log_pattern_matched = False
    for pattern in key_patterns:
        if any(_loose_log_pattern_matches(pattern, item) for item in signature.log_patterns):
            log_pattern_matched = True
            score += 1.0
            evidence.append(f"log_pattern:{pattern}")

    if "system/fvSolution" in key_files and not keys.get("target_entries"):
        risks.append("broad_fvsolution_skill_missing_target_entries")
        score -= 1.0
    if _extra_boundary_patches_should_downrank_missing_only_skill(signature, skill):
        risks.append("extra_patches_not_missing_patch_repair")
        score -= 1.25

    specific_error_types = error_types - GENERIC_ERROR_TYPES
    target_or_error_or_log_matched = (
        error_type_matched
        or log_pattern_matched
        or any(item.startswith("target_entry:") for item in evidence)
    )
    if skill.skill_type == "repair" and level != "universal" and not target_or_error_or_log_matched:
        risks.append("repair_target_error_log_overlap_missing")
        return 0.0, evidence, risks
    if repair_file_overlap_missing:
        strong_nonfile_signature = (
            bool(specific_error_types and error_type_matched)
            and log_pattern_matched
            and not mentioned
        ) or _numerical_stability_generic_fpe_context_matches(signature, skill, log_pattern_matched)
        if strong_nonfile_signature:
            risks.append("repair_file_overlap_unobserved_but_specific_error_and_log_matched")
        else:
            return 0.0, evidence, risks
    if skill.skill_type == "repair" and specific_error_types and not error_type_matched and not log_pattern_matched:
        risks.append("weak_retrieval_without_error_or_log_match")
        if not allow_error_mismatch_context:
            score = min(score, min_score_below_adoption())

    return score, evidence, risks


def _is_evolved_universal_skill(skill: Skill) -> bool:
    level = scope_level(skill) or str(skill.retrieval_keys.get("scope_level") or "")
    if level != "universal":
        return False
    if skill.policy.get("basic_guideline_layer") is True:
        return False
    if skill.policy.get("source") == "basic_guideline":
        return False
    if "base_guideline" in set(skill.retrieval_keys.get("task_tags", [])):
        return False
    return True


def _loose_log_pattern_matches(pattern: str, value: str) -> bool:
    pattern_lc = pattern.lower()
    value_lc = value.lower()
    if pattern_lc in value_lc:
        return True
    return pattern_lc.replace("_", " ") in value_lc.replace("_", " ")


def _has_context_companion_evidence(evidence: list[str]) -> bool:
    has_file = any(item.startswith("file:") for item in evidence)
    has_solver = any(item.startswith("solver:") for item in evidence)
    specific_hits = sum(
        1
        for item in evidence
        if item.startswith(
            (
                "target_entry:",
                "field:",
                "equation_family:",
                "matrix_type:",
                "mesh_feature:",
                "physics_tag:",
            )
        )
    )
    return has_file and (has_solver or specific_hits >= 2)


def _extra_boundary_patches_can_use_mismatch_skill(signature: FailureSignature, error_types: set[str]) -> bool:
    return (
        signature.error_type == "boundary_field_inconsistent"
        and "boundary_patch_type_mismatch" in error_types
        and bool(signature.evidence.get("extra_patches"))
    )


def _extra_boundary_patches_should_downrank_missing_only_skill(signature: FailureSignature, skill: Skill) -> bool:
    if signature.error_type != "boundary_field_inconsistent":
        return False
    if not signature.evidence.get("extra_patches") or signature.evidence.get("missing_patches"):
        return False
    text = _skill_policy_text(skill)
    if "boundary_patch_type_mismatch" in skill.retrieval_keys.get("error_types", []):
        return False
    if "extra" in text or "mismatch" in text or "type mismatch" in text:
        return False
    return "missing" in text or "add_missing" in text


def _alpha_zero_fpe_context_matches(signature: FailureSignature, skill: Skill) -> bool:
    if signature.error_type != "floating_point_exception":
        return False
    keys = skill.retrieval_keys
    if "floating_point_exception" not in set(keys.get("error_types", [])):
        return False
    text = _signature_text(signature)
    files = {str(item).lower() for item in keys.get("files", [])}
    fields = {str(item).lower() for item in keys.get("fields", [])}
    alpha_scoped = any(item.startswith("0/alpha.") for item in files) or any(
        item.startswith("alpha.") for item in fields
    )
    if not alpha_scoped:
        return False
    solver_scoped = "multiphaseinterfoam" in {str(item).lower() for item in keys.get("solvers", [])}
    solver_matches = (signature.solver or "").lower() == "multiphaseinterfoam"
    if solver_scoped and not solver_matches:
        return False
    mentions_alpha = "alpha." in text or "phase fraction" in text or "phase-fraction" in text
    mentions_zero = "uniform 0" in text or "all zero" in text or "all-zero" in text or "zero phase" in text
    mentions_internal = "internalfield" in text or "internal field" in text
    return mentions_alpha and mentions_zero and mentions_internal


def _numerical_stability_generic_fpe_context_matches(
    signature: FailureSignature,
    skill: Skill,
    log_pattern_matched: bool,
) -> bool:
    if signature.error_type != "floating_point_exception":
        return False
    if "numerical_stabilization" not in {str(item) for item in skill.retrieval_keys.get("task_tags", [])}:
        return False
    key_solvers = {str(item) for item in skill.retrieval_keys.get("solvers", [])}
    if key_solvers and signature.solver not in key_solvers:
        return False
    return log_pattern_matched


def _sutherland_transport_entry_context_matches(signature: FailureSignature, skill: Skill) -> bool:
    if signature.error_type != "foam_fatal_error":
        return False
    keys = skill.retrieval_keys
    if "thermophysical_sutherland_transport_entry_missing" not in set(keys.get("error_types", [])):
        return False
    text = _signature_text(signature)
    has_file = "constant/thermophysicalproperties" in text
    has_sutherland = "sutherland" in text
    has_transport = "transport" in text
    has_entries = (" as" in text or "'as'" in text or '"as"' in text) and (
        " ts" in text or "'ts'" in text or '"ts"' in text
    )
    return has_file and has_sutherland and has_transport and has_entries


def _skill_policy_text(skill: Skill) -> str:
    return " ".join(
        [
            str(skill.skill_id),
            str(skill.retrieval_keys),
            str(skill.policy),
        ]
    ).lower()


def _normalize_case_file_signal(value: str) -> str:
    normalized = value.replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return normalized


def _file_pattern_hits(patterns: set[str], paths: set[str]) -> set[str]:
    hits: set[str] = set()
    for pattern in patterns:
        for path in paths:
            if pattern == path or fnmatchcase(path, pattern) or fnmatchcase(pattern, path):
                hits.add(pattern)
    return hits


def min_score_below_adoption() -> float:
    return 0.99


def _signature_text(signature: FailureSignature) -> str:
    parts = [
        signature.error_type,
        signature.error_location or "",
        signature.solver or "",
        " ".join(signature.mentioned_files),
        " ".join(signature.log_patterns),
        " ".join(signature.physics_tags),
        str(signature.evidence),
    ]
    return " ".join(parts).lower()


def _entry_matches(entry: str, signature_text: str) -> bool:
    normalized = entry.strip().lower()
    if not normalized:
        return False
    if normalized in signature_text:
        return True
    parts = [part for part in normalized.split("/") if part]
    if len(parts) > 1:
        parent = "/".join(parts[:-1])
        leaf = parts[-1]
        if parent not in signature_text:
            return False
        return any(
            marker in signature_text
            for marker in (
                f"entry '{leaf}' not found",
                f'entry "{leaf}" not found',
                f"keyword {leaf} is undefined",
                f"file: {parent}/{leaf}",
            )
        )
    return _token_matches(parts[0], signature_text) if parts else False


def _field_matches(field: str, signature_text: str) -> bool:
    normalized = field.strip().lower()
    if not normalized:
        return False
    needles = {
        f"'{normalized}'",
        f'"{normalized}"',
        f" {normalized} ",
        f"/{normalized}",
        f"solving for {normalized}",
    }
    padded = f" {signature_text} "
    return any(needle in padded for needle in needles) or _token_matches(normalized, signature_text)


def _token_matches(token: str, signature_text: str) -> bool:
    normalized = token.strip().lower().replace("_", " ")
    if not normalized:
        return False
    escaped = re.escape(normalized)
    return bool(re.search(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", signature_text))
