from __future__ import annotations

import re
from fnmatch import fnmatchcase
from dataclasses import dataclass, field

from evocfd.contracts import FailureSignature, Skill
from evocfd.mcp_server import MCPDispatcher

from .scope_policy import risk_profile, scope_level


@dataclass(frozen=True)
class ApplicabilityDecision:
    accepted: bool
    skill_id: str
    reasons: list[str] = field(default_factory=list)
    required_fallback: bool = False


def evaluate_applicability(
    skill: Skill,
    signature: FailureSignature,
    dispatcher: MCPDispatcher,
    *,
    case_path: str | None = None,
) -> ApplicabilityDecision:
    """Conservative evidence gate before a skill can be injected."""

    reasons: list[str] = []
    level = scope_level(skill) or str(skill.retrieval_keys.get("scope_level") or "")
    risk = risk_profile(skill)
    if (
        risk.get("requires_llm_confirmation")
        and skill.policy.get("skill_mode") == "macro_tool_plan"
        and not _high_risk_repair_macro_is_bounded(skill, signature)
    ):
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=["high-risk macro skill requires LLM confirmation and cannot be auto-adopted"],
            required_fallback=True,
        )
    if risk.get("requires_llm_confirmation") and skill.policy.get("skill_mode") == "macro_tool_plan":
        reasons.append("bounded high-risk repair macro has exact evidence and validation guard")
    if level == "universal" and skill.skill_type == "repair" and risk.get("can_modify_case"):
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=["universal repair skills may not directly modify case files"],
            required_fallback=True,
        )
    negative_conditions = set(skill.policy.get("negative_conditions", []))
    if signature.error_type in negative_conditions:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[f"negative condition matched: {signature.error_type}"],
            required_fallback=True,
        )

    if signature.error_type == "floating_point_exception" and not (
        _alpha_zero_fpe_context_matches(skill, signature)
        or _numerical_stability_fpe_context_matches(skill, signature)
    ):
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=["floating_point_exception is generic and cannot justify skill adoption alone"],
            required_fallback=True,
        )
    if signature.error_type == "floating_point_exception":
        if _alpha_zero_fpe_context_matches(skill, signature):
            reasons.append("specific alpha zero phase-fraction evidence justifies floating_point_exception repair")
        else:
            reasons.append("solver-specific numerical-stability evidence justifies floating_point_exception repair")

    skill_solvers = set(skill.retrieval_keys.get("solvers", []))
    if skill_solvers and signature.solver and signature.solver not in skill_solvers:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[f"signature solver {signature.solver} is not allowed by skill solvers {sorted(skill_solvers)}"],
            required_fallback=True,
        )
    if skill.skill_type == "repair" and skill_solvers and not signature.solver:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=["repair skill has solver scope but failure signature has no solver evidence"],
            required_fallback=True,
        )

    retrieval_files = _normalized_values(skill.retrieval_keys.get("files", skill.retrieval_keys.get("affected_files", [])))
    signature_files = _normalized_values(signature.mentioned_files)
    if skill.skill_type == "repair" and retrieval_files:
        signature_text = _signature_text(signature)
        text_file_hits = {item for item in retrieval_files if item and item.lower() in signature_text}
        strong_nonfile_signature = _strong_specific_error_and_log_match(
            skill, signature
        ) or _numerical_stability_fpe_context_matches(skill, signature)
        if not signature_files and not text_file_hits:
            if strong_nonfile_signature:
                reasons.append("repair skill file scope unobserved, but specific error type and log pattern matched")
            else:
                return ApplicabilityDecision(
                    accepted=False,
                    skill_id=skill.skill_id,
                    reasons=[
                        "repair skill affected files are not observed in failure evidence: "
                        f"{sorted(retrieval_files)}"
                    ],
                    required_fallback=True,
                )
        if signature_files and not _paths_overlap(retrieval_files, signature_files) and not text_file_hits:
            return ApplicabilityDecision(
                accepted=False,
                skill_id=skill.skill_id,
                reasons=[
                    "repair skill affected files do not overlap failure files: "
                    f"{sorted(retrieval_files)} vs {sorted(signature_files)}"
                ],
                required_fallback=True,
            )

    if skill.skill_type == "repair":
        target_decision = _evaluate_repair_target_scope(skill, signature, retrieval_files, signature_files)
        if target_decision:
            return target_decision

    condition_reason = _matched_anti_condition(skill, signature)
    if condition_reason:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[condition_reason],
            required_fallback=True,
        )

    required_reason = None if skill.skill_type == "repair" else _missing_required_evidence(skill, signature)
    if required_reason:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[required_reason],
            required_fallback=True,
        )

    required_tools = set(skill.policy.get("required_tools", []))
    if "inspect_mesh_boundary" in required_tools:
        if not case_path:
            return ApplicabilityDecision(
                accepted=False,
                skill_id=skill.skill_id,
                reasons=["case_path required to inspect mesh boundary"],
                required_fallback=True,
            )
        result = dispatcher.dispatch("inspect_mesh_boundary", {"case_path": case_path})
        if result.status != "success":
            return ApplicabilityDecision(
                accepted=False,
                skill_id=skill.skill_id,
                reasons=["required mesh boundary inspection failed"],
                required_fallback=True,
            )
        reasons.append("mesh boundary inspection succeeded")

    required_error_types = set(skill.policy.get("required_error_types", []))
    if required_error_types and signature.error_type not in required_error_types:
        if _extra_boundary_patches_can_satisfy_mismatch_requirement(signature, required_error_types):
            reasons.append("boundary_field_inconsistent extra_patches satisfies boundary_patch_type_mismatch policy")
        elif _sutherland_transport_log_can_satisfy_requirement(signature, required_error_types):
            reasons.append("Sutherland transport missing As/Ts log satisfies thermophysical transport policy")
        else:
            return ApplicabilityDecision(
                accepted=False,
                skill_id=skill.skill_id,
                reasons=[f"signature error type {signature.error_type} is not allowed by policy"],
                required_fallback=True,
            )

    if skill.skill_type == "repair" and _missing_repair_core_overlap(skill, signature):
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=["repair skill has no target-entry, error-type, or log-pattern overlap with failure evidence"],
            required_fallback=True,
        )

    if not reasons:
        reasons.append("no blocking negative condition found")
    return ApplicabilityDecision(accepted=True, skill_id=skill.skill_id, reasons=reasons)


def _extra_boundary_patches_can_satisfy_mismatch_requirement(
    signature: FailureSignature, required_error_types: set[str]
) -> bool:
    return (
        signature.error_type == "boundary_field_inconsistent"
        and "boundary_patch_type_mismatch" in required_error_types
        and bool(signature.evidence.get("extra_patches"))
    )


def _high_risk_repair_macro_is_bounded(skill: Skill, signature: FailureSignature) -> bool:
    if skill.skill_type != "repair":
        return False
    required_error_types = {str(item) for item in skill.policy.get("required_error_types", []) if item}
    if required_error_types and signature.error_type not in required_error_types:
        return False
    if not _error_type_overlaps(skill, signature):
        return False
    allowed_tools = {str(item) for item in skill.policy.get("allowed_tools", []) if item}
    plan_tools = {str(action.tool_name) for action in skill.tool_plan}
    tools = plan_tools or allowed_tools
    if not tools or "validate_case_static" not in tools:
        return False
    if signature.error_type == "dictionary_text_encoding_risk":
        return tools <= {"write_openfoam_file", "validate_case_static"}
    if signature.error_type == "numerical_instability":
        return tools <= {"set_simple_numerical_stabilization", "validate_case_static"}
    return False


def _sutherland_transport_log_can_satisfy_requirement(
    signature: FailureSignature, required_error_types: set[str]
) -> bool:
    return (
        signature.error_type == "foam_fatal_error"
        and "thermophysical_sutherland_transport_entry_missing" in required_error_types
        and _signature_has_sutherland_transport_missing_entries(signature)
    )


def _error_type_overlaps(skill: Skill, signature: FailureSignature) -> bool:
    error_types = {str(item) for item in skill.retrieval_keys.get("error_types", []) if item}
    if error_types and signature.error_type in error_types:
        return True
    return _extra_boundary_patches_can_satisfy_mismatch_requirement(
        signature, error_types
    ) or _sutherland_transport_log_can_satisfy_requirement(signature, error_types)


def _missing_repair_core_overlap(skill: Skill, signature: FailureSignature) -> bool:
    target_entries = _normalized_entries(skill.retrieval_keys.get("target_entries", []))
    mechanism = skill.policy.get("mechanism") if isinstance(skill.policy.get("mechanism"), dict) else {}
    primary_target = str(mechanism.get("primary_target_entry") or "").strip()
    if primary_target:
        target_entries.add(_normalize_entry(primary_target))
    error_types = {str(item) for item in skill.retrieval_keys.get("error_types", []) if item}
    log_patterns = [str(item).lower() for item in skill.retrieval_keys.get("log_patterns", []) if item]
    signature_text = _signature_text(signature)
    has_target = any(_entry_matches(entry, signature_text) for entry in target_entries)
    has_error = _error_type_overlaps(skill, signature)
    has_log = any(pattern and pattern in signature_text for pattern in log_patterns)
    return bool(target_entries or error_types or log_patterns) and not (has_target or has_error or has_log)


def _strong_specific_error_and_log_match(skill: Skill, signature: FailureSignature) -> bool:
    error_types = {
        str(item)
        for item in skill.retrieval_keys.get("error_types", [])
        if item and str(item) not in {"floating_point_exception", "foam_fatal_error"}
    }
    if not error_types or signature.error_type not in error_types:
        return False
    signature_text = _signature_text(signature)
    log_patterns = [str(item).lower() for item in skill.retrieval_keys.get("log_patterns", []) if item]
    return bool(log_patterns and any(_loose_text_match(pattern, signature_text) for pattern in log_patterns))


def _alpha_zero_fpe_context_matches(skill: Skill, signature: FailureSignature) -> bool:
    if signature.error_type != "floating_point_exception":
        return False
    if "floating_point_exception" not in set(skill.retrieval_keys.get("error_types", [])):
        return False
    text = _signature_text(signature)
    files = {str(item).lower() for item in skill.retrieval_keys.get("files", [])}
    fields = {str(item).lower() for item in skill.retrieval_keys.get("fields", [])}
    alpha_scoped = any(item.startswith("0/alpha.") for item in files) or any(
        item.startswith("alpha.") for item in fields
    )
    if not alpha_scoped:
        return False
    skill_solvers = {str(item).lower() for item in skill.retrieval_keys.get("solvers", [])}
    if "multiphaseinterfoam" in skill_solvers and (signature.solver or "").lower() != "multiphaseinterfoam":
        return False
    mentions_alpha = "alpha." in text or "phase fraction" in text or "phase-fraction" in text
    mentions_zero = "uniform 0" in text or "all zero" in text or "all-zero" in text or "zero phase" in text
    mentions_internal = "internalfield" in text or "internal field" in text
    return mentions_alpha and mentions_zero and mentions_internal


def _numerical_stability_fpe_context_matches(skill: Skill, signature: FailureSignature) -> bool:
    if signature.error_type != "floating_point_exception":
        return False
    task_tags = {str(item) for item in skill.retrieval_keys.get("task_tags", [])}
    if "numerical_stabilization" not in task_tags:
        return False
    skill_solvers = {str(item).lower() for item in skill.retrieval_keys.get("solvers", [])}
    if skill_solvers and (signature.solver or "").lower() not in skill_solvers:
        return False
    signature_text = _signature_text(signature)
    log_patterns = [str(item).lower() for item in skill.retrieval_keys.get("log_patterns", []) if item]
    return bool(log_patterns and any(_loose_text_match(pattern, signature_text) for pattern in log_patterns))


def _signature_has_sutherland_transport_missing_entries(signature: FailureSignature) -> bool:
    text = _signature_text(signature)
    has_file = "constant/thermophysicalproperties" in text
    has_sutherland = "sutherland" in text
    has_transport = "transport" in text
    has_entries = (" as" in text or "'as'" in text or '"as"' in text) and (
        " ts" in text or "'ts'" in text or '"ts"' in text
    )
    return has_file and has_sutherland and has_transport and has_entries


def _evaluate_repair_target_scope(
    skill: Skill,
    signature: FailureSignature,
    retrieval_files: set[str],
    signature_files: set[str],
) -> ApplicabilityDecision | None:
    if _bounded_numerical_stabilization_macro(skill, signature):
        return None
    if _numerical_stability_fpe_context_matches(skill, signature):
        return None
    target_entries = _normalized_entries(skill.retrieval_keys.get("target_entries", []))
    mechanism = skill.policy.get("mechanism") if isinstance(skill.policy.get("mechanism"), dict) else {}
    primary_target = str(mechanism.get("primary_target_entry") or "").strip()
    if primary_target:
        target_entries.add(_normalize_entry(primary_target))
    failure_signature = mechanism.get("failure_signature") if isinstance(mechanism.get("failure_signature"), dict) else {}
    failure_path = str(failure_signature.get("dictionary_path") or "").strip()
    if failure_path:
        target_entries.add(_normalize_entry(failure_path))

    if not target_entries:
        return None

    signature_text = _signature_text(signature)
    entry_hits = [entry for entry in target_entries if _entry_matches(entry, signature_text)]
    scoped_files = retrieval_files | _normalized_values(failure_signature.get("file"))
    high_precision_file = any(
        item.startswith(("system/fvSolution", "system/fvSchemes", "constant/turbulenceProperties"))
        for item in scoped_files | signature_files
    )

    signature_paths = _signature_dictionary_paths(signature)
    if high_precision_file and not entry_hits:
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[
                "repair skill target entries do not match failure evidence: "
                f"{sorted(target_entries)} vs {sorted(signature_paths) or ['<none>']}"
            ],
            required_fallback=True,
        )

    target_roots = {_entry_root(item) for item in target_entries}
    signature_roots = {_entry_root(item) for item in signature_paths}
    if target_roots and signature_roots and target_roots.isdisjoint(signature_roots):
        return ApplicabilityDecision(
            accepted=False,
            skill_id=skill.skill_id,
            reasons=[
                "repair skill dictionary target root does not match failure root: "
                f"{sorted(target_roots)} vs {sorted(signature_roots)}"
            ],
            required_fallback=True,
        )
    return None


def _bounded_numerical_stabilization_macro(skill: Skill, signature: FailureSignature) -> bool:
    if signature.error_type != "numerical_instability":
        return False
    if skill.policy.get("skill_mode") != "macro_tool_plan":
        return False
    tools = {str(action.tool_name) for action in skill.tool_plan} or {
        str(item) for item in skill.policy.get("allowed_tools", []) if item
    }
    return bool(tools) and tools <= {"set_simple_numerical_stabilization", "validate_case_static"}


def _loose_text_match(pattern: str, value: str) -> bool:
    pattern_lc = pattern.lower()
    value_lc = value.lower()
    if pattern_lc in value_lc:
        return True
    return pattern_lc.replace("_", " ") in value_lc.replace("_", " ")


def _matched_anti_condition(skill: Skill, signature: FailureSignature) -> str | None:
    conditions = skill.policy.get("anti_conditions") or skill.policy.get("negative_evidence") or []
    text = _signature_text(signature)
    for condition in _iter_condition_strings(conditions):
        if condition and condition in text:
            return f"anti condition matched: {condition}"
    return None


def _missing_required_evidence(skill: Skill, signature: FailureSignature) -> str | None:
    required = skill.policy.get("required_evidence") or []
    required_items = list(_iter_condition_strings(required))
    if not required_items:
        return None
    text = _signature_text(signature)
    missing = [item for item in required_items if item and item not in text]
    if missing:
        return f"required evidence missing: {missing[:3]}"
    return None


def _normalized_values(value: object) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = [str(item) for item in value if item is not None and str(item).strip()]
    else:
        items = [str(value)]
    return {_normalize_case_file_signal(item) for item in items if _normalize_case_file_signal(item)}


def _normalized_entries(value: object) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = [str(item) for item in value if item is not None and str(item).strip()]
    else:
        items = [str(value)]
    return {_normalize_entry(item) for item in items if _normalize_entry(item)}


def _normalize_entry(value: str) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"').strip("/")
    for prefix in ("system/fvSolution/", "system/fvSchemes/", "constant/turbulenceProperties/"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :]
    return normalized


def _normalize_case_file_signal(value: str) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            parts = normalized.split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else normalized
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            rel = normalized[normalized.index(marker) + 1 :]
            parts = rel.split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else rel
    return normalized


def _paths_overlap(left: set[str], right: set[str]) -> bool:
    for left_item in left:
        for right_item in right:
            if left_item == right_item:
                return True
            if fnmatchcase(right_item, left_item) or fnmatchcase(left_item, right_item):
                return True
            if left_item.startswith(f"{right_item}/") or right_item.startswith(f"{left_item}/"):
                return True
    return False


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
    return " ".join(parts).replace("\\", "/").lower()


def _entry_matches(entry: str, signature_text: str) -> bool:
    normalized = _normalize_entry(entry).lower()
    if not normalized:
        return False
    if normalized in signature_text:
        return True
    parts = [part for part in normalized.split("/") if part]
    if len(parts) > 1:
        parent = "/".join(parts[:-1])
        leaf = parts[-1]
        return parent in signature_text and leaf in signature_text
    return bool(re.search(rf"(?<![a-z0-9_]){re.escape(normalized)}(?![a-z0-9_])", signature_text))


def _signature_dictionary_paths(signature: FailureSignature) -> set[str]:
    text_parts = [signature.error_location or "", str(signature.evidence), " ".join(signature.log_patterns)]
    text = " ".join(text_parts).replace("\\", "/")
    paths = {_normalize_entry(match) for match in re.findall(r"(?:system/fvSolution|system/fvSchemes|constant/turbulenceProperties)/[A-Za-z0-9_./()|,-]+", text)}
    for match in re.findall(r"\b(?:solvers|PIMPLE|PISO|SIMPLE|divSchemes|laplacianSchemes|wallDist)/[A-Za-z0-9_./()|,-]+", text):
        paths.add(_normalize_entry(match))
    for key in ("dictionary_path", "path", "entry", "keyword"):
        value = signature.evidence.get(key) if isinstance(signature.evidence, dict) else None
        if isinstance(value, str):
            paths.add(_normalize_entry(value))
    return {item for item in paths if item}


def _entry_root(entry: str) -> str:
    normalized = _normalize_entry(entry)
    parts = [part for part in normalized.split("/") if part]
    if not parts:
        return normalized
    if parts[0] in {"solvers", "PIMPLE", "PISO", "SIMPLE", "divSchemes", "laplacianSchemes", "wallDist"}:
        return parts[0]
    return parts[0]


def _iter_condition_strings(value: object):
    if isinstance(value, str):
        yield value.lower()
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_condition_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_condition_strings(item)
