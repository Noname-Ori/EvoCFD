from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.contracts import Skill

from .scope_policy import risk_profile, scope_level


@dataclass(frozen=True)
class RetrievedSetupSkill:
    skill: Skill
    score: float
    matched_evidence: list[str] = field(default_factory=list)
    risk_flags: list[str] = field(default_factory=list)


def retrieve_setup_skills(
    context: Any,
    skills: list[Skill],
    *,
    min_score: float = 1.0,
    top_k: int = 5,
    phase: str = "preventive",
) -> list[RetrievedSetupSkill]:
    retrieved: list[RetrievedSetupSkill] = []
    signature = setup_signature_from_context(context)
    for skill in skills:
        if skill.skill_type != "setup":
            continue
        if skill.policy.get("automatic_adoption") == "disabled_until_review":
            continue
        if _is_low_score_setup_skill(skill):
            continue
        if _is_evolved_universal_skill(skill):
            continue
        score, evidence, risks = _score_setup_skill(signature, skill, phase=phase)
        if score >= min_score:
            retrieved.append(RetrievedSetupSkill(skill=skill, score=score, matched_evidence=evidence, risk_flags=risks))
    return sorted(retrieved, key=lambda item: item.score, reverse=True)[:top_k]


def setup_signature_from_context(context: Any) -> dict[str, Any]:
    intent = getattr(context, "intent", None)
    reference = getattr(context, "reference", None)
    assumptions = list(getattr(context, "assumptions", []) or [])
    files = {
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "constant/polyMesh/boundary",
    }
    case_file_texts: list[str] = []
    case_path = _context_case_path(context)
    if case_path is not None:
        for relative_path in (
            "system/controlDict",
            "system/fvSchemes",
            "system/fvSolution",
            "constant/turbulenceProperties",
            "constant/thermophysicalProperties",
            "constant/transportProperties",
        ):
            path = case_path / relative_path
            if not path.is_file():
                continue
            files.add(relative_path)
            try:
                case_file_texts.append(f"{relative_path}\n{path.read_text(encoding='utf-8', errors='ignore')[:1600]}")
            except OSError:
                continue
    if reference is not None:
        files.update(getattr(reference, "initial_field_files", []) or [])
    for assumption in assumptions:
        evidence = getattr(assumption, "evidence", {}) or {}
        evidence_file = evidence.get("file") if isinstance(evidence, dict) else None
        if evidence_file:
            files.add(str(evidence_file).replace("\\", "/"))
        key = str(getattr(assumption, "key", ""))
        if key.startswith("fields."):
            parts = key.split(".")
            if len(parts) >= 2:
                files.add(f"0/{parts[1]}")
    boundary_requirements = list(getattr(intent, "boundary_requirements", []) or []) if intent is not None else []
    postprocess_requests = list(getattr(intent, "postprocess_requests", []) or []) if intent is not None else []
    for requirement in boundary_requirements:
        if isinstance(requirement, dict) and requirement.get("field"):
            files.add(f"0/{requirement['field']}")
    reference_path = getattr(reference, "case_path", None) if reference is not None else None
    context_text_parts = [
        getattr(intent, "description", "") if intent is not None else "",
        getattr(intent, "solver_hint", "") if intent is not None else "",
        " ".join(str(item) for item in (getattr(intent, "physics_tags", []) or [])) if intent is not None else "",
    ]
    for assumption in assumptions:
        context_text_parts.append(str(getattr(assumption, "key", "")))
        context_text_parts.append(str(getattr(assumption, "value", "")))
        evidence = getattr(assumption, "evidence", {}) or {}
        if isinstance(evidence, dict):
            context_text_parts.extend(str(item) for item in evidence.values())
    context_text_parts.extend(str(item) for item in boundary_requirements)
    context_text_parts.extend(str(getattr(item, "item", item)) for item in postprocess_requests)
    context_text_parts.extend(str(getattr(item, "reference_case", "")) for item in postprocess_requests)
    context_text_parts.extend(case_file_texts)
    context_text = " ".join(str(item) for item in context_text_parts if item is not None)
    physics_tags = _setup_physics_tags_from_context(
        explicit_tags=list(getattr(intent, "physics_tags", []) or []) if intent is not None else [],
        solver=getattr(intent, "solver_hint", None) if intent is not None else None,
        files=files,
        text=context_text,
        reference_path=str(reference_path or ""),
    )
    observed_error_types = {
        str(getattr(assumption, "key", "")).lower()
        for assumption in assumptions
        if str(getattr(assumption, "key", "")).lower()
    }
    for assumption in assumptions:
        evidence = getattr(assumption, "evidence", {}) or {}
        if isinstance(evidence, dict):
            for key in ("type", "error_type"):
                if evidence.get(key):
                    observed_error_types.add(str(evidence[key]).lower())
    return {
        "error_type": "setup_openfoam_case",
        "observed_error_types": sorted(observed_error_types),
        "solver": getattr(intent, "solver_hint", None) if intent is not None else None,
        "physics_tags": physics_tags,
        "task_tags": ["setup", "openfoam_case"],
        "files": sorted(_normalize_case_file_signal(item) for item in files if item),
        "reference_case_path": reference_path,
        "reference_families": _reference_families(str(reference_path or "")),
        "boundary_requirements": boundary_requirements,
        "postprocess_requests": [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item
            for item in postprocess_requests
        ],
        "text": context_text.replace("\\", "/").lower(),
    }


def _context_case_path(context: Any) -> Path | None:
    value = getattr(context, "case_path", None)
    if value is None:
        return None
    try:
        path = Path(value)
    except TypeError:
        return None
    return path if path.exists() else None


def _setup_physics_tags_from_context(
    *,
    explicit_tags: list[str],
    solver: str | None,
    files: set[str],
    text: str,
    reference_path: str,
) -> list[str]:
    tags = {str(item).lower() for item in explicit_tags if str(item).strip()}
    lower = f"{text} {reference_path}".replace("\\", "/").lower()
    solver_lower = str(solver or "").lower()
    if solver_lower.startswith("rho") or "constant/thermophysicalproperties" in files or "thermophysicalproperties" in lower:
        tags.add("compressible")
    if "simulationtype ras" in lower or "rasmodel" in lower or {"0/k", "0/epsilon", "0/omega"} & files:
        tags.update({"ras", "rans", "turbulent"})
    if "simulationtype laminar" in lower:
        tags.add("laminar")
    if "simulationtype les" in lower or "lesproperties" in lower:
        tags.add("les")
    if "simulationtype dns" in lower:
        tags.add("dns")
    if any(token in lower for token in ("airfoil", "aero", "wing", "farfield", "naca", "multi-element", "multielement")):
        tags.update({"external_aero", "external_flow"})
    if "jet" in lower or "nozzle" in lower:
        tags.update({"jet", "free_shear"})
    if any(token in lower for token in ("mach", "m=", "supersonic", "transonic", "shock")):
        tags.add("compressible")
    if any(token in lower for token in ("supersonic", "m=7", "mach 1.", "mach 2", "mach 3", "mach 4", "mach 5", "mach 6", "mach 7")):
        tags.add("supersonic")
    if "transonic" in lower:
        tags.add("transonic")
    return sorted(tags)


def _is_low_score_setup_skill(skill: Skill, *, threshold: float = 45.0) -> bool:
    score = _latest_skill_score(skill)
    return score is not None and score < threshold


def _latest_skill_score(skill: Skill) -> float | None:
    latest: float | None = None
    for item in skill.history or []:
        if not isinstance(item, dict):
            continue
        value = item.get("score_after")
        if isinstance(value, (int, float)):
            latest = float(value)
    return latest


def setup_skill_context_items(
    retrieved: list[RetrievedSetupSkill],
    *,
    records: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in retrieved:
        record = records.get(item.skill.skill_id) if records else None
        items.append(
            {
                "skill_id": item.skill.skill_id,
                "skill_type": item.skill.skill_type,
                "intent": item.skill.intent,
                "score": item.score,
                "matched_evidence": item.matched_evidence,
                "risk_flags": item.risk_flags,
                "retrieval_keys": item.skill.retrieval_keys,
                "policy": item.skill.policy,
                "preconditions": item.skill.preconditions,
                "forbidden_actions": item.skill.forbidden_actions,
                "tool_plan": [action.model_dump(mode="json") for action in item.skill.tool_plan],
                "validation_protocol": item.skill.validation_protocol,
                "skill_md": getattr(record, "semantic_doc", None),
                "mcp_yaml": getattr(record, "mcp", None),
                "review_yaml": getattr(record, "review", None),
            }
        )
    return items


def _score_setup_skill(signature: dict[str, Any], skill: Skill, *, phase: str = "preventive") -> tuple[float, list[str], list[str]]:
    keys = skill.retrieval_keys
    level = scope_level(skill) or str(keys.get("scope_level") or "")
    risk = risk_profile(skill)
    score = 0.0
    evidence: list[str] = []
    risks: list[str] = []
    signature_text = str(signature.get("text") or "")
    signature_files = set(signature.get("files", []))
    anti = [item for item in _condition_strings(skill.policy.get("anti_conditions")) if item]
    for item in anti:
        if item in signature_text or item in signature_files:
            risks.append(f"anti_condition:{item}")
            risks.append("match_class:contextual")
            return 0.0, evidence, risks
    error_types = set(keys.get("error_types", []))
    diagnostic_error_types = error_types - {"setup_openfoam_case"}
    observed_error_types = {str(item).lower() for item in signature.get("observed_error_types", [])}
    diagnostic_hits = sorted({str(item).lower() for item in diagnostic_error_types} & observed_error_types)
    if diagnostic_error_types and phase == "diagnostic" and not diagnostic_hits:
        risks.append("diagnostic_setup_skill_requires_observed_failure")
        return 0.0, evidence, risks
    if diagnostic_error_types and phase != "diagnostic":
        risks.append("diagnostic_setup_skill_without_observed_failure")
    if diagnostic_hits:
        score += 1.5 * len(diagnostic_hits)
        evidence.extend(f"diagnostic_error_type:{item}" for item in diagnostic_hits)

    if signature["error_type"] in set(keys.get("error_types", [])):
        score += 1.5
        evidence.append("error_type:setup_openfoam_case")

    key_task_tags = set(keys.get("task_tags", []))
    task_hits = sorted(key_task_tags & set(signature["task_tags"]))
    if task_hits:
        score += 0.8 * len(task_hits)
        evidence.extend(f"task_tag:{item}" for item in task_hits)

    key_files = {_normalize_case_file_signal(str(item)) for item in keys.get("files", [])}
    file_hits = sorted(key_files & set(signature["files"]))
    if file_hits:
        score += min(4.0, 1.0 * len(file_hits))
        evidence.extend(f"file:{item}" for item in file_hits)

    key_solvers = set(keys.get("solvers", []))
    if signature["solver"] and key_solvers and signature["solver"] not in key_solvers and level != "universal":
        risks.append(f"solver_mismatch:{signature['solver']}")
        return 0.0, evidence, risks
    if signature["solver"] and signature["solver"] in key_solvers:
        score += 2.0
        evidence.append(f"solver:{signature['solver']}")
    if level == "universal":
        risks.append("scope:universal")
        score -= 0.25
    elif level == "openfoam_structural":
        risks.append("scope:openfoam_structural")
    elif level:
        risks.append(f"scope:{level}")
    if risk.get("requires_llm_confirmation"):
        risks.append("risk_requires_llm_confirmation")

    key_physics = set(keys.get("physics_tags", []))
    physics_decision = _exclusive_physics_mismatch(key_physics, set(signature["physics_tags"]))
    if physics_decision:
        risks.append(physics_decision)
        risks.append("match_class:contextual")
        return 0.0, evidence, risks
    physics_hits = sorted(key_physics & set(signature["physics_tags"]))
    if physics_hits:
        score += 1.0 * len(physics_hits)
        evidence.extend(f"physics:{item}" for item in physics_hits)
    elif key_physics:
        risks.append("physics_scope_not_observed")

    reference_hits = _reference_hits(keys, signature)
    if reference_hits:
        score += 1.5
        evidence.extend(reference_hits)

    key_mesh = set(keys.get("mesh_conditions", []))
    if key_mesh and not signature.get("mesh_conditions"):
        risks.append("mesh_conditions_not_observed_in_setup_context")

    target_entries = _setup_target_entries(skill)
    target_hits = [entry for entry in target_entries if _entry_matches(entry, signature_text)]
    if target_hits:
        score += 1.5 * len(target_hits)
        evidence.extend(f"target_entry:{entry}" for entry in target_hits)
    elif target_entries:
        risks.append("target_entry_not_observed_in_setup_context")

    if level == "openfoam_structural" and not (file_hits or target_hits):
        risks.append("structural_scope_file_or_target_overlap_missing")
        risks.append("match_class:contextual")
        return 0.0, evidence, risks

    required = [item for item in _condition_strings(skill.policy.get("required_evidence")) if item]
    missing_required = [
        item
        for item in required
        if item not in signature_text and item not in signature_files and not any(item.endswith(f"/{file}") for file in signature_files)
    ]
    if missing_required:
        risks.append(f"required_evidence_missing:{missing_required[:3]}")
        if phase == "diagnostic":
            risks.append("match_class:contextual")
            return 0.0, evidence, risks
        risks.append("required_evidence_unobserved_preventive")

    if skill.policy.get("skill_mode") == "macro_tool_plan" and _has_high_risk_setup_macro(skill):
        risks.append("high_risk_setup_macro_requires_agent_review")
        score -= 2.0

    if key_solvers and not signature.get("solver"):
        risks.append("solver_scope_not_observed")
        score = min(score, 0.9)

    match_class = _setup_match_class(
        evidence=evidence,
        risks=risks,
        target_entries=target_entries,
        key_physics=key_physics,
        key_solvers=key_solvers,
        preventive=phase != "diagnostic",
        diagnostic_preventive=bool(diagnostic_error_types and phase != "diagnostic"),
    )
    risks.append(f"match_class:{match_class}")
    if match_class == "contextual":
        score = min(score, 0.9)

    return max(0.0, score), evidence, risks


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


def _setup_target_entries(skill: Skill) -> set[str]:
    entries = {_normalize_entry(str(item)) for item in skill.retrieval_keys.get("target_entries", []) if item}
    mechanism = skill.policy.get("mechanism") if isinstance(skill.policy.get("mechanism"), dict) else {}
    primary = mechanism.get("primary_target_entry")
    if primary:
        entries.add(_normalize_entry(str(primary)))
    failure_signature = mechanism.get("failure_signature") if isinstance(mechanism.get("failure_signature"), dict) else {}
    dictionary_path = failure_signature.get("dictionary_path")
    if dictionary_path:
        entries.add(_normalize_entry(str(dictionary_path)))
    return {item for item in entries if item}


def _setup_match_class(
    *,
    evidence: list[str],
    risks: list[str],
    target_entries: set[str],
    key_physics: set[str],
    key_solvers: set[str],
    preventive: bool = False,
    diagnostic_preventive: bool = False,
) -> str:
    has_file = any(item.startswith("file:") for item in evidence)
    has_solver = any(item.startswith("solver:") for item in evidence) or not key_solvers
    has_physics = any(item.startswith("physics:") for item in evidence) or not key_physics
    has_target = any(item.startswith("target_entry:") for item in evidence) or not target_entries
    if has_file and has_solver and has_physics and has_target:
        return "exact" if target_entries else "compatible"
    if (preventive or diagnostic_preventive) and has_file and has_solver and has_physics:
        return "compatible_preventive"
    if has_file and has_solver and has_physics and not target_entries:
        return "compatible"
    if "target_entry_not_observed_in_setup_context" in risks or "physics_scope_not_observed" in risks:
        return "contextual"
    return "contextual"


def _exclusive_physics_mismatch(key_physics: set[str], signature_physics: set[str]) -> str | None:
    key = {str(item).lower() for item in key_physics}
    sig = {str(item).lower() for item in signature_physics}
    turbulent_modes = {"ras", "les", "turbulent"}
    key_turbulent_modes = key & turbulent_modes
    if "laminar" in key and not key_turbulent_modes and (sig & turbulent_modes) and "laminar" not in sig:
        return "exclusive_physics_mismatch:laminar_vs_turbulent"
    if key_turbulent_modes and "laminar" not in key and "laminar" in sig and not (sig & turbulent_modes):
        return "exclusive_physics_mismatch:turbulent_vs_laminar"
    return None


def _reference_hits(keys: dict[str, Any], signature: dict[str, Any]) -> list[str]:
    reference_path = str(signature.get("reference_case_path") or "")
    if not reference_path:
        return []
    hits: list[str] = []
    key_families = [str(item) for item in keys.get("reference_families", [])]
    key_patterns = [str(item) for item in keys.get("log_patterns", [])]
    key_texts = key_families + key_patterns
    for item in key_texts:
        if item and (item in reference_path or reference_path in item):
            hits.append(f"reference:{item}")
    return hits[:2]


def _reference_families(reference_path: str) -> list[str]:
    parts = [part for part in reference_path.replace("\\", "/").split("/") if part]
    families = []
    for index in range(1, min(len(parts), 3) + 1):
        families.append("/".join(parts[:index]))
    return families


def _has_high_risk_setup_macro(skill: Skill) -> bool:
    for action in skill.tool_plan:
        if action.tool_name != "write_openfoam_file":
            continue
        rel = str(action.arguments.get("relative_path", ""))
        if rel.startswith(("system/", "0/", "constant/")) and not action.arguments.get("create_only"):
            return True
    return False


def _normalize_case_file_signal(value: str) -> str:
    normalized = value.replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return normalized


def _normalize_entry(value: str) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"').strip("/")
    for prefix in ("system/fvSolution/", "system/fvSchemes/", "constant/turbulenceProperties/"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :]
    return normalized


def _entry_matches(entry: str, text: str) -> bool:
    normalized = _normalize_entry(entry).lower()
    if not normalized:
        return False
    if normalized in text:
        return True
    parts = [part for part in normalized.split("/") if part]
    if len(parts) > 1:
        parent = "/".join(parts[:-1])
        leaf = parts[-1]
        return parent in text and leaf in text
    return normalized in text


def _condition_strings(value: object):
    if isinstance(value, str):
        yield value.replace("\\", "/").strip().strip('"').lower()
    elif isinstance(value, dict):
        for item in value.values():
            yield from _condition_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _condition_strings(item)
