from __future__ import annotations

from typing import Any


SCOPE_LEVELS = {
    "universal",
    "openfoam_structural",
    "solver_family",
    "physics_family",
    "case_pattern",
    "exact_signature",
}

RISK_LEVELS = {"low", "medium", "high"}

LOW_RISK_MUTATIONS = {"validate_only", "diagnostic_guidance", "add_missing_structure"}
HIGH_RISK_MUTATIONS = {"change_solver_controls", "change_physics_model"}

STRUCTURAL_ERROR_TYPES = {
    "dictionary_text_encoding_risk",
    "dictionary_redundant_nested_block",
    "dictionary_block_path_literal",
    "dictionary_parse_error",
    "invalid_request",
}

SOLVER_CONTROL_TARGETS = {
    "pimple",
    "piso",
    "simple",
    "maxalphaco",
    "maxco",
    "maxdeltat",
    "solvers",
    "relaxationfactors",
    "thermophysicalproperties",
    "turbulenceproperties",
    "waveproperties",
}


def normalize_scope(
    raw: Any,
    *,
    skill_type: str,
    retrieval_keys: dict[str, Any],
    policy: dict[str, Any],
    tool_plan: list[Any] | None = None,
) -> dict[str, Any]:
    scope = raw if isinstance(raw, dict) else {}
    inferred = infer_scope_level(skill_type=skill_type, retrieval_keys=retrieval_keys, policy=policy, tool_plan=tool_plan)
    level = str(scope.get("level") or inferred)
    if level not in SCOPE_LEVELS:
        level = inferred
    risk = normalize_risk(policy.get("risk"), skill_type=skill_type, retrieval_keys=retrieval_keys, policy=policy, tool_plan=tool_plan)
    if level == "universal" and not universal_scope_allowed(retrieval_keys=retrieval_keys, risk=risk):
        level = "openfoam_structural" if _has_structural_basis(retrieval_keys, policy) else inferred
        if level == "universal":
            level = "exact_signature" if skill_type == "repair" else "solver_family"
    required_context = scope.get("required_context") if isinstance(scope.get("required_context"), dict) else {}
    disallowed_context = scope.get("disallowed_context") if isinstance(scope.get("disallowed_context"), dict) else {}
    return {
        "level": level,
        "confidence": _choice(str(scope.get("confidence") or "medium"), {"high", "medium", "low"}, "medium"),
        "generalization_basis": _string_list(scope.get("generalization_basis")) or _default_generalization_basis(level, retrieval_keys, policy),
        "required_context": {
            "solvers": _string_list(required_context.get("solvers")) or _string_list(retrieval_keys.get("solvers")),
            "files": _string_list(required_context.get("files")) or _string_list(retrieval_keys.get("files", retrieval_keys.get("affected_files"))),
            "target_entries": _string_list(required_context.get("target_entries")) or _string_list(retrieval_keys.get("target_entries")),
            "physics_tags": _string_list(required_context.get("physics_tags")) or _string_list(retrieval_keys.get("physics_tags")),
            "error_types": _string_list(required_context.get("error_types")) or _string_list(retrieval_keys.get("error_types")),
            "log_patterns": _string_list(required_context.get("log_patterns")) or _string_list(retrieval_keys.get("log_patterns")),
        },
        "disallowed_context": {
            "solvers": _string_list(disallowed_context.get("solvers")),
            "files": _string_list(disallowed_context.get("files")),
            "target_entries": _string_list(disallowed_context.get("target_entries")),
            "physics_tags": _string_list(disallowed_context.get("physics_tags")),
            "error_types": _string_list(disallowed_context.get("error_types")),
        },
    }


def normalize_risk(
    raw: Any,
    *,
    skill_type: str,
    retrieval_keys: dict[str, Any],
    policy: dict[str, Any],
    tool_plan: list[Any] | None = None,
) -> dict[str, Any]:
    risk = raw if isinstance(raw, dict) else {}
    mutation_type = str(risk.get("mutation_type") or infer_mutation_type(retrieval_keys, policy, tool_plan))
    level = str(risk.get("level") or infer_risk_level(mutation_type, policy, tool_plan))
    if level not in RISK_LEVELS:
        level = infer_risk_level(mutation_type, policy, tool_plan)
    can_modify = risk.get("can_modify_case")
    if can_modify is None:
        can_modify = mutation_type not in {"validate_only", "diagnostic_guidance"}
    requires_llm_confirmation = risk.get("requires_llm_confirmation")
    if requires_llm_confirmation is None:
        requires_llm_confirmation = level == "high" or mutation_type in HIGH_RISK_MUTATIONS
    return {
        "level": level,
        "mutation_type": mutation_type,
        "can_modify_case": bool(can_modify),
        "requires_llm_confirmation": bool(requires_llm_confirmation),
    }


def infer_scope_level(
    *,
    skill_type: str,
    retrieval_keys: dict[str, Any],
    policy: dict[str, Any],
    tool_plan: list[Any] | None = None,
) -> str:
    solvers = _string_list(retrieval_keys.get("solvers"))
    files = _string_list(retrieval_keys.get("files", retrieval_keys.get("affected_files")))
    targets = _string_list(retrieval_keys.get("target_entries"))
    physics = _string_list(retrieval_keys.get("physics_tags"))
    errors = set(_string_list(retrieval_keys.get("error_types")))
    logs = _string_list(retrieval_keys.get("log_patterns"))
    mutation = infer_mutation_type(retrieval_keys, policy, tool_plan)
    if _is_tool_contract_skill(retrieval_keys, policy) and mutation in {"diagnostic_guidance", "validate_only"}:
        return "universal"
    if _has_structural_basis(retrieval_keys, policy) and not solvers and not physics:
        return "openfoam_structural"
    if skill_type == "repair":
        if files and (targets or errors or logs):
            return "exact_signature"
        if solvers:
            return "solver_family"
        return "exact_signature"
    if solvers:
        return "solver_family"
    if physics:
        return "physics_family"
    if files or targets:
        return "openfoam_structural"
    return "universal"


def infer_mutation_type(retrieval_keys: dict[str, Any], policy: dict[str, Any], tool_plan: list[Any] | None = None) -> str:
    tool_names = _tool_names(tool_plan)
    tool_names.update(_string_list(policy.get("allowed_tools")))
    tool_names.update(_string_list(policy.get("required_tools")))
    files = " ".join(_string_list(retrieval_keys.get("files", retrieval_keys.get("affected_files")))).lower()
    targets = " ".join(_string_list(retrieval_keys.get("target_entries"))).lower()
    text = f"{files} {targets} {' '.join(tool_names).lower()}"
    if not tool_names or tool_names <= {"validate_case_static", "inspect_case", "inspect_mesh_boundary", "inspect_openfoam_dict", "read_openfoam_file"}:
        return "diagnostic_guidance"
    if tool_names <= {"validate_case_static"}:
        return "validate_only"
    if any(item in text for item in ("thermophysicalproperties", "turbulenceproperties", "waveproperties", "alphawater", "alpha.water")):
        return "change_physics_model"
    if any(item in text for item in ("fvsolution", "fvschemes", "pimple", "piso", "simple", "maxco", "maxalphaco", "solvers")):
        return "change_solver_controls"
    if any(tool in tool_names for tool in {"patch_dictionary_entry", "patch_dictionary_block", "remove_control_dict_functions", "remove_dictionary_block"}):
        return "patch_dictionary_entry"
    if any(tool in tool_names for tool in {"create_field_file", "reconcile_boundary_fields", "patch_boundary_field", "write_openfoam_file"}):
        return "add_missing_structure"
    return "diagnostic_guidance"


def infer_risk_level(mutation_type: str, policy: dict[str, Any], tool_plan: list[Any] | None = None) -> str:
    if mutation_type in HIGH_RISK_MUTATIONS:
        return "high"
    if mutation_type in {"patch_dictionary_entry"}:
        return "medium"
    if _tool_names(tool_plan) & {"write_openfoam_file", "remove_control_dict_functions", "remove_dictionary_block"}:
        return "medium"
    return "low"


def universal_scope_allowed(*, retrieval_keys: dict[str, Any], risk: dict[str, Any]) -> bool:
    if risk.get("level") != "low":
        return False
    mutation_type = str(risk.get("mutation_type") or "")
    if mutation_type not in {"diagnostic_guidance", "validate_only"}:
        return False
    if risk.get("can_modify_case"):
        return False
    targets = {item.lower().replace("_", "") for item in _string_list(retrieval_keys.get("target_entries"))}
    if targets & SOLVER_CONTROL_TARGETS:
        return False
    text = " ".join(
        _string_list(retrieval_keys.get("files", retrieval_keys.get("affected_files")))
        + _string_list(retrieval_keys.get("physics_tags"))
        + _string_list(retrieval_keys.get("task_tags"))
    ).lower()
    if any(marker in text for marker in ("wave", "cavitation", "combustion", "thermo", "turbulence", "mules")):
        return False
    return True


def scope_level(skill_or_policy: Any) -> str:
    policy = getattr(skill_or_policy, "policy", skill_or_policy)
    if isinstance(policy, dict):
        scope = policy.get("scope")
        if isinstance(scope, dict) and scope.get("level") in SCOPE_LEVELS:
            return str(scope["level"])
    return ""


def risk_profile(skill_or_policy: Any) -> dict[str, Any]:
    policy = getattr(skill_or_policy, "policy", skill_or_policy)
    if isinstance(policy, dict) and isinstance(policy.get("risk"), dict):
        return policy["risk"]
    return {}


def hard_filters_for_scope(scope: dict[str, Any], risk: dict[str, Any], *, skill_type: str) -> dict[str, bool]:
    level = str(scope.get("level") or "")
    required = scope.get("required_context") if isinstance(scope.get("required_context"), dict) else {}
    has_files = bool(_string_list(required.get("files")))
    has_targets = bool(_string_list(required.get("target_entries")))
    has_solvers = bool(_string_list(required.get("solvers")))
    can_modify = bool(risk.get("can_modify_case"))
    if level == "universal":
        return {
            "require_file_overlap": can_modify and has_files,
            "require_target_entry_overlap": can_modify and has_targets,
            "require_solver_overlap": can_modify and has_solvers,
        }
    if level == "openfoam_structural":
        return {"require_file_overlap": True, "require_target_entry_overlap": has_targets, "require_solver_overlap": False}
    if skill_type == "repair":
        return {"require_file_overlap": True, "require_target_entry_overlap": True, "require_solver_overlap": has_solvers}
    return {
        "require_file_overlap": can_modify and has_files,
        "require_target_entry_overlap": can_modify and has_targets,
        "require_solver_overlap": has_solvers,
    }


def _default_generalization_basis(level: str, retrieval_keys: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    if level == "universal":
        if _is_tool_contract_skill(retrieval_keys, policy):
            return ["tool_api_contract"]
        return ["openfoam_dictionary_syntax"]
    if level == "openfoam_structural":
        return ["openfoam_case_structure"]
    return ["source_trace_signature"]


def _has_structural_basis(retrieval_keys: dict[str, Any], policy: dict[str, Any]) -> bool:
    errors = set(_string_list(retrieval_keys.get("error_types")))
    task_tags = {item.lower() for item in _string_list(retrieval_keys.get("task_tags"))}
    files = " ".join(_string_list(retrieval_keys.get("files", retrieval_keys.get("affected_files")))).lower()
    return bool(errors & STRUCTURAL_ERROR_TYPES) or "structural_dictionary_repair" in task_tags or "boundaryfield" in files or "boundary_field" in str(policy).lower()


def _is_tool_contract_skill(retrieval_keys: dict[str, Any], policy: dict[str, Any]) -> bool:
    text = " ".join(
        _string_list(retrieval_keys.get("error_types"))
        + _string_list(retrieval_keys.get("log_patterns"))
        + _string_list(policy.get("allowed_tools"))
        + _string_list(policy.get("required_tools"))
    ).lower()
    return "invalid_request" in text or "must be a mapping" in text or "tool_api_contract" in text


def _tool_names(tool_plan: list[Any] | None) -> set[str]:
    names: set[str] = set()
    for action in tool_plan or []:
        tool_name = getattr(action, "tool_name", None)
        if tool_name:
            names.add(str(tool_name))
    return names


def _choice(value: str, allowed: set[str], default: str) -> str:
    return value if value in allowed else default


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item).strip()]
    if isinstance(value, (set, tuple)):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return [str(value)] if str(value).strip() else []
