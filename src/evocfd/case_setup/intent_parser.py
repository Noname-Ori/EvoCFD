from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Protocol

from evocfd.contracts import CaseIntent
from evocfd.postprocessing import normalize_postprocess_requests


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


SYSTEM_PROMPT = """You are the user-requirement parser for an OpenFOAM case generation system.
Return only a JSON object that fits this schema:
{
  "case_id": "short stable ascii id",
  "description": "original user CFD requirement",
  "mesh_path": null or "path string",
  "physics_tags": ["lowercase tags such as incompressible, turbulent, external_flow"],
  "solver_hint": null or "OpenFOAM solver name",
  "boundary_requirements": [
    {"patch": "name or role", "type": "OpenFOAM patch field type if known", "value": "value if known"}
  ],
  "runtime_controls": {"endTime": number if known, "deltaT": number if known},
  "postprocess_requests": [
    {
      "item": "one of field_extrema|residual_summary|y_plus|wall_shear_stress|wall_cp_cf|force_coefficients|line_profiles|surface_distribution|probe_timeseries|reattachment_length|mass_flow_balance|tmr_reference_compare",
      "patches": ["optional patch names or roles"],
      "fields": ["optional field names"],
      "stations": "optional explicit stations or tmr_reference",
      "normalization": "optional normalization evidence, e.g. freestream",
      "reference_data": {"optional": "scalar or curve reference data for this requested physical quantity"},
      "reference_case": "optional TMR short name"
    }
  ],
  "postprocess_references": [
    {
      "reference_id": "short stable id",
      "item": "postprocess item this reference belongs to",
      "quantity": "physical quantity, e.g. Cf, Cp, Cl, Cd, y_plus",
      "kind": "scalar|series|curve",
      "metric": "normalized scalar metric key when kind is scalar",
      "expected": "numeric scalar reference when kind is scalar",
      "points": [{"x": number, "value": number}],
      "file_path": "optional path to a reference data file",
      "independent_variable": "x|y|time|station",
      "tolerance_abs": "optional absolute tolerance",
      "tolerance_rel": "optional relative tolerance",
      "tolerance_rmse": "optional curve RMSE tolerance",
      "tolerance_mean_abs_relative": "optional curve mean relative tolerance",
      "normalization": {"magUInf": number, "rhoInf": number, "patch": "optional wall patch"},
      "actual": {"kind": "wall_cf_from_wall_shear", "patch": "wall patch", "magUInf": number}
    }
  ],
  "edit_profile": {
    "explicit_parameters": [
      {"kind": "solver|runtime|boundary|gravity|mrf|rheology|turbulence|phase", "name": "short name", "value": "only if explicit"}
    ],
    "forbidden_solvers": ["solver names explicitly rejected by the user"],
    "mesh_coupled_names": [{"kind": "patch|cellZone|faceZone|pointZone", "name": "mesh name"}]
  }
}
Use conservative guesses. Do not invent numeric values when absent.
Solver parsing rules:
- If the text explicitly says "target solver is X", "using X", "use X", or "OpenFOAM solver X", set solver_hint to X.
- If a solver name appears in a rejected context such as "do not use X", "do not choose X", "avoid X", or "forbidden X", add it to edit_profile.forbidden_solvers and do not set solver_hint to X.
- Never infer a compressible solver from a sentence that says low-speed incompressible constant-density smoke test.
boundary_requirements is patch-level setup intent, not a full field-by-field boundaryField table:
- Include concrete patch requirements for primary physical boundary fields only when the patch and type are explicit.
- Do not split every patch into separate pressure/turbulence/internal-field requirements.
- If the text says "for p", "for pressure", "for nut", "for nuTilda", "for k", "for epsilon", or similar, keep that evidence in description only unless the requested patch field type is the main physical boundary condition for the case.
- Prefer a short list of user-overridden patch roles over exhaustive patch-field expansion."""


def parse_case_intent(
    user_requirement: str,
    *,
    mesh_path: Path | str | None = None,
    solver_override: str | None = None,
    client: JsonChatClient | None = None,
) -> CaseIntent:
    """Parse a natural-language CFD request into a validated EvoCFD intent."""

    if client is None:
        intent = heuristic_case_intent(user_requirement, mesh_path=mesh_path)
        return _apply_solver_override(intent, solver_override)

    payload = client.chat_json(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "user_requirement": user_requirement,
                        "mesh_path": str(mesh_path) if mesh_path is not None else None,
                        "solver_override": solver_override,
                    },
                    ensure_ascii=False,
                ),
            },
        ],
        temperature=0.0,
    )
    explicit_solver = _explicit_solver_from_text(user_requirement)
    forbidden_solvers = _forbidden_solvers_from_text(user_requirement)
    if solver_override:
        _force_solver_override_payload(payload, solver_override)
        _mark_solver_conflict_payload(payload, user_requirement, solver_override)
    elif explicit_solver:
        _force_solver_override_payload(payload, explicit_solver)
    else:
        _drop_forbidden_solver_payload(payload, forbidden_solvers)
    if mesh_path is not None and not payload.get("mesh_path"):
        payload["mesh_path"] = str(mesh_path)
    payload.setdefault("description", user_requirement)
    payload.setdefault("case_id", _stable_case_id(user_requirement))
    payload.setdefault("physics_tags", [])
    payload.setdefault("boundary_requirements", [])
    payload.setdefault("runtime_controls", {})
    payload.setdefault("postprocess_requests", [])
    payload.setdefault("postprocess_references", [])
    payload.setdefault("edit_profile", {})
    if payload.get("physics_tags") is None:
        payload["physics_tags"] = []
    if payload.get("boundary_requirements") is None:
        payload["boundary_requirements"] = []
    if payload.get("runtime_controls") is None:
        payload["runtime_controls"] = {}
    if payload.get("postprocess_requests") is None:
        payload["postprocess_requests"] = []
    if payload.get("postprocess_references") is None:
        payload["postprocess_references"] = []
    if payload.get("edit_profile") is None:
        payload["edit_profile"] = {}
    if not str(payload.get("solver_hint") or "").strip():
        forbidden_lower = {solver.lower() for solver in forbidden_solvers}
        fallback_solver = _solver_from_payload_physics(payload, forbidden_lower)
        if fallback_solver is None:
            heuristic_solver = heuristic_case_intent(user_requirement, mesh_path=mesh_path).solver_hint
            if heuristic_solver and heuristic_solver.lower() not in forbidden_lower:
                fallback_solver = heuristic_solver
        if fallback_solver:
            payload["solver_hint"] = fallback_solver
    payload["boundary_requirements"] = _normalize_llm_boundary_requirements(payload["boundary_requirements"])
    payload["postprocess_requests"] = normalize_postprocess_requests(payload.get("postprocess_requests"))
    payload["postprocess_references"] = _normalize_postprocess_references(payload.get("postprocess_references"))
    payload["edit_profile"] = _normalize_intent_edit_profile(user_requirement, payload)
    return CaseIntent.model_validate(payload)


def _apply_solver_override(intent: CaseIntent, solver_override: str | None) -> CaseIntent:
    solver = str(solver_override or "").strip()
    if not solver:
        return intent
    payload = intent.model_dump()
    _force_solver_override_payload(payload, solver)
    _mark_solver_conflict_payload(payload, payload.get("description") or "", solver)
    payload["edit_profile"] = _normalize_intent_edit_profile(
        payload.get("description") or "",
        {
            "solver_hint": solver,
            "boundary_requirements": payload.get("boundary_requirements", []),
            "runtime_controls": payload.get("runtime_controls", {}),
            "postprocess_requests": payload.get("postprocess_requests", []),
            "postprocess_references": payload.get("postprocess_references", []),
            "edit_profile": payload.get("edit_profile", {}),
        },
    )
    return CaseIntent.model_validate(payload)


def _force_solver_override_payload(payload: dict[str, Any], solver: str) -> None:
    solver = str(solver).strip()
    if not solver:
        return
    payload["solver_hint"] = solver
    edit_profile = payload.get("edit_profile")
    if not isinstance(edit_profile, dict):
        return
    explicit = edit_profile.get("explicit_parameters")
    if not isinstance(explicit, list):
        return
    edit_profile["explicit_parameters"] = [
        item
        for item in explicit
        if not (
            isinstance(item, dict)
            and str(item.get("kind", "")).lower() == "solver"
            and str(item.get("name", "")).lower() == "application"
        )
    ]


def _mark_solver_conflict_payload(payload: dict[str, Any], user_requirement: str, solver: str) -> None:
    explicit_solver = _explicit_solver_from_text(user_requirement)
    if not explicit_solver or explicit_solver.lower() == str(solver).lower():
        return
    edit_profile = payload.setdefault("edit_profile", {})
    if not isinstance(edit_profile, dict):
        edit_profile = {}
        payload["edit_profile"] = edit_profile
    edit_profile["solver_conflict"] = {
        "text_solver": explicit_solver,
        "authoritative_solver": str(solver),
        "policy": "solver_override_and_reference_case_are_authoritative",
    }
    payload["physics_tags"] = []
    payload["boundary_requirements"] = []
    payload["runtime_controls"] = {}


def heuristic_case_intent(
    user_requirement: str,
    *,
    mesh_path: Path | str | None = None,
) -> CaseIntent:
    text = user_requirement.lower()
    tags: list[str] = []
    solver_hint: str | None = None

    keyword_tags = [
        ("incompressible", ["\u4e0d\u53ef\u538b", "incompressible", "\u4f4e\u901f"], []),
        ("compressible", ["\u53ef\u538b", "compressible", "\u9ad8\u901f", "\u6fc0\u6ce2"], ["\u4e0d\u53ef\u538b", "incompressible"]),
        ("turbulent", ["\u6e4d\u6d41", "turbulent", "rans", "les"], []),
        ("laminar", ["\u5c42\u6d41", "laminar"], []),
        ("multiphase", ["\u591a\u76f8", "multiphase", "\u4e24\u76f8", "two-phase", "free surface"], []),
        ("heat_transfer", ["\u4f20\u70ed", "\u6362\u70ed", "temperature", "\u6e29\u5ea6", "thermal"], []),
        ("external_flow", ["\u5916\u6d41", "\u7ed5\u6d41", "airfoil", "\u7ffc\u578b", "\u6c7d\u8f66", "\u5706\u67f1"], []),
        ("steady", ["\u7a33\u6001", "steady"], []),
        ("transient", ["\u77ac\u6001", "transient", "\u975e\u5b9a\u5e38"], []),
    ]
    for tag, keywords, excludes in keyword_tags:
        if any(keyword in text for keyword in keywords) and not any(ex in text for ex in excludes):
            tags.append(tag)

    solver_hint = _explicit_solver_from_text(user_requirement)
    if solver_hint is None:
        if "multiphase" in tags:
            solver_hint = "interFoam"
        elif "compressible" in tags:
            solver_hint = "rhoPimpleFoam" if "transient" in tags else "rhoSimpleFoam"
        elif "incompressible" in tags and "transient" in tags:
            solver_hint = "pimpleFoam"
        elif "incompressible" in tags:
            solver_hint = "simpleFoam"

    boundary_requirements = _extract_boundary_requirements(user_requirement)
    return CaseIntent(
        case_id=_stable_case_id(user_requirement),
        description=user_requirement,
        mesh_path=Path(mesh_path) if mesh_path is not None else None,
        physics_tags=tags,
        solver_hint=solver_hint,
        boundary_requirements=boundary_requirements,
        runtime_controls=_extract_runtime_controls(user_requirement),
        postprocess_requests=normalize_postprocess_requests(_extract_postprocess_requests(user_requirement)),
        postprocess_references=[],
        edit_profile=_normalize_intent_edit_profile(
            user_requirement,
            {
                "solver_hint": solver_hint,
                "boundary_requirements": boundary_requirements,
                "runtime_controls": _extract_runtime_controls(user_requirement),
                "postprocess_requests": _extract_postprocess_requests(user_requirement),
                "postprocess_references": [],
            },
        ),
    )


def _explicit_solver_from_text(user_requirement: str) -> str | None:
    mentions: list[tuple[int, int, str]] = []
    for solver in _known_solver_patterns():
        for match in _solver_mentions(user_requirement, solver):
            if _solver_mention_is_forbidden(user_requirement, match.start(), match.end()):
                continue
            mentions.append((_solver_mention_score(user_requirement, match.start()), match.start(), solver))
    if not mentions:
        return None
    mentions.sort(key=lambda item: (-item[0], item[1]))
    return mentions[0][2]


def _forbidden_solvers_from_text(user_requirement: str) -> list[str]:
    forbidden: list[str] = []
    for solver in _known_solver_patterns():
        for match in _solver_mentions(user_requirement, solver):
            if _solver_mention_is_forbidden(user_requirement, match.start(), match.end()):
                forbidden.append(solver)
                break
    return forbidden


def _solver_mentions(text: str, solver: str) -> list[re.Match[str]]:
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(solver)}(?![A-Za-z0-9_])", re.IGNORECASE)
    return list(pattern.finditer(text))


def _solver_mention_is_forbidden(text: str, start: int, end: int) -> bool:
    sentence_start = max(text.rfind(mark, 0, start) for mark in [".", "!", "?", "\n", ";", "\u3002", "\uff01", "\uff1f", "\uff1b"])
    segment = text[sentence_start + 1 : end].lower()
    negation_patterns = [
        r"\bdo\s+not\s+(?:choose|use|select|run|set)\b",
        r"\bdon't\s+(?:choose|use|select|run|set)\b",
        r"\bnot\s+(?:choose|use|select|run|set|with)\b",
        r"\bnever\s+(?:choose|use|select|run|set)\b",
        r"\bavoid(?:\s+using)?\b",
        r"\bforbidden\b",
        r"\bexclude\b",
        r"\bnot\s+recommended\b",
        '\u4e0d\u8981(?:\u9009\u62e9|\u4f7f\u7528|\u8bbe\u4e3a)?',
        '\u4e0d\u80fd(?:\u9009\u62e9|\u4f7f\u7528|\u8bbe\u4e3a)?',
        '\u7981\u6b62(?:\u9009\u62e9|\u4f7f\u7528|\u8bbe\u4e3a)?',
        '\u907f\u514d(?:\u9009\u62e9|\u4f7f\u7528)?',
    ]
    return any(re.search(pattern, segment, flags=re.IGNORECASE) for pattern in negation_patterns)


def _solver_mention_score(text: str, start: int) -> int:
    window = text[max(0, start - 80) : start].lower()
    if re.search(r"(?:target|authoritative|required|use|using|solver|application|openfoam solver)\s*(?:is|=|:|as|with|to)?\s*$", window):
        return 3
    if re.search('(?:\u76ee\u6807|\u6307\u5b9a|\u4f7f\u7528|\u6c42\u89e3\u5668)\\s*(?:\u4e3a|\u662f|:|\uff1a)?\\s*$', window):
        return 3
    return 1


def _drop_forbidden_solver_payload(payload: dict[str, Any], forbidden_solvers: list[str]) -> None:
    if not forbidden_solvers:
        return
    forbidden_lower = {solver.lower() for solver in forbidden_solvers}
    solver_hint = str(payload.get("solver_hint") or "")
    if solver_hint.lower() in forbidden_lower:
        payload["solver_hint"] = _solver_from_payload_physics(payload, forbidden_lower)
    edit_profile = payload.get("edit_profile")
    if not isinstance(edit_profile, dict):
        edit_profile = {}
        payload["edit_profile"] = edit_profile
    existing = [
        str(item)
        for item in edit_profile.get("forbidden_solvers", [])
        if isinstance(item, str) and item.strip()
    ]
    seen = {item.lower() for item in existing}
    for solver in forbidden_solvers:
        if solver.lower() not in seen:
            existing.append(solver)
            seen.add(solver.lower())
    edit_profile["forbidden_solvers"] = existing


def _solver_from_payload_physics(payload: dict[str, Any], forbidden_lower: set[str]) -> str | None:
    tags = {
        str(tag).lower()
        for tag in payload.get("physics_tags", [])
        if isinstance(tag, str)
    }
    runtime_controls = payload.get("runtime_controls") if isinstance(payload.get("runtime_controls"), dict) else {}
    transient = "transient" in tags or any(str(value).lower() in {"transient", "unsteady"} for value in runtime_controls.values())
    candidates: list[str] = []
    if "multiphase" in tags:
        candidates.append("interFoam")
    if "compressible" in tags:
        candidates.append("rhoPimpleFoam" if transient else "rhoSimpleFoam")
    if "incompressible" in tags:
        candidates.append("pimpleFoam" if transient else "simpleFoam")
    for candidate in candidates:
        if candidate.lower() not in forbidden_lower:
            return candidate
    return None


def _known_solver_patterns() -> list[str]:
    return [
        "chtMultiRegionFoam",
        "compressibleInterIsoFoam",
        "compressibleInterFoam",
        "multiphaseEulerFoam",
        "twoPhaseEulerFoam",
        "multiphaseInterFoam",
        "scalarTransportFoam",
        "buoyantBoussinesqPimpleFoam",
        "buoyantBoussinesqSimpleFoam",
        "rhoPimpleAdiabaticFoam",
        "buoyantSimpleFoam",
        "buoyantPimpleFoam",
        "rhoCentralFoam",
        "reactingParcelFoam",
        "rhoReactingFoam",
        "reactingFoam",
        "rhoPimpleFoam",
        "rhoSimpleFoam",
        "potentialFoam",
        "laplacianFoam",
        "boundaryFoam",
        "cavitatingFoam",
        "driftFluxFoam",
        "interIsoFoam",
        "sonicLiquidFoam",
        "pimpleFoam",
        "simpleFoam",
        "pisoFoam",
        "icoFoam",
        "sonicFoam",
        "solidFoam",
        "dnsFoam",
        "interFoam",
    ]


def _stable_case_id(text: str) -> str:
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:32]
    return f"{slug or 'case'}_{digest}"


def _extract_boundary_requirements(text: str) -> list[dict[str, Any]]:
    requirements: list[dict[str, Any]] = []
    lowered = text.lower()
    if any(word in lowered for word in ["\u5165\u53e3", "inlet"]):
        requirements.append({"patch": "inlet", "type": "fixedValue"})
    if any(word in lowered for word in ["\u51fa\u53e3", "outlet"]):
        requirements.append({"patch": "outlet", "type": "zeroGradient"})
    if any(word in lowered for word in ["\u58c1\u9762", "wall", "walls"]):
        requirements.append({"patch": "wall", "type": "noSlip"})
    return requirements


def _extract_postprocess_requests(text: str) -> list[dict[str, Any]]:
    lowered = text.lower()
    requests: list[dict[str, Any]] = []

    def add(item: str, **extra: Any) -> None:
        record = {"item": item}
        record.update({key: value for key, value in extra.items() if value is not None})
        requests.append(record)

    if any(token in lowered for token in ("postprocess", "post-process", "\u540e\u5904\u7406", "compare", "\u5bf9\u6bd4", "reference")):
        add("field_extrema")
    if re.search(r"\by\+|yplus|y-plus|y_plus\b", lowered):
        add("y_plus")
    if re.search('\\bwall\\s*shear|wall\\s*shear\\s*stress|skin[- ]?friction|\\bcf\\b|\u6469\u64e6', lowered):
        add("wall_shear_stress")
    if re.search('\\bcp\\b|\\bcf\\b|pressure coefficient|skin[- ]?friction coefficient|\u538b\u529b\u7cfb\u6570|\u6469\u64e6\u7cfb\u6570', lowered):
        add("wall_cp_cf", normalization="freestream")
    if re.search('\\b(cl|cd|cm)\\b|lift|drag|moment|force coefficient|\u529b\u7cfb\u6570|\u5347\u529b|\u963b\u529b', lowered):
        add("force_coefficients")
    if re.search('profile|profiles|station|sample line|velocity profile|\u5256\u9762|\u7ad9\u4f4d|\u91c7\u6837\u7ebf', lowered):
        add("line_profiles", stations="tmr_reference" if "tmr" in lowered else None)
    if re.search('reattachment|\u518d\u9644\u7740|\u5206\u79bb\u518d\u9644', lowered):
        add("reattachment_length")
    if re.search('mass flow|mass-flow|\u6d41\u91cf\u5e73\u8861|\u8d28\u91cf\u6d41\u91cf', lowered):
        add("mass_flow_balance")
    if re.search('probe|timeseries|time series|\u76d1\u6d4b\u70b9|\u63a2\u9488', lowered):
        add("probe_timeseries")
    if "tmr" in lowered and re.search('compare|comparison|reference|\u5bf9\u6bd4|\u53c2\u8003', lowered):
        case_match = re.search(r"\b(2DZP|2DANW|BFSTMR|2DWMH|2DCJ|2DML|2DFDCTMR|ASJ|ATB|NACA)\b", text, re.IGNORECASE)
        add("tmr_reference_compare", reference_case=case_match.group(1).upper() if case_match else None)
    return requests


def _normalize_postprocess_references(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    references: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        record = dict(item)
        quantity = str(record.get("quantity") or record.get("metric") or "").strip()
        if not quantity:
            continue
        reference_id = str(record.get("reference_id") or record.get("id") or f"reference_{index + 1}").strip()
        record["reference_id"] = reference_id or f"reference_{index + 1}"
        record["quantity"] = quantity
        if not record.get("item"):
            record["item"] = _postprocess_item_for_reference_quantity(quantity)
        if not record.get("kind"):
            record["kind"] = "series" if record.get("points") or record.get("file_path") else "scalar"
        if record.get("file_path") is not None:
            record["file_path"] = str(record["file_path"])
        if record.get("points") is None:
            record["points"] = []
        if record.get("normalization") is None:
            record["normalization"] = {}
        if record.get("actual") is None:
            record["actual"] = {}
        if not str(record.get("independent_variable") or "").strip():
            record["independent_variable"] = "x"
        key = str(record["reference_id"])
        if key in seen:
            continue
        seen.add(key)
        references.append(record)
    return references


def _postprocess_item_for_reference_quantity(quantity: str) -> str:
    name = quantity.strip().lower().replace(" ", "_")
    if name in {"cf", "skin_friction", "skinfr", "cp", "pressure_coefficient"}:
        return "wall_cp_cf"
    if name in {"cl", "cd", "cm", "lift", "drag", "moment"}:
        return "force_coefficients"
    if name in {"yplus", "y_plus"}:
        return "y_plus"
    return "tmr_reference_compare"


def _normalize_llm_boundary_requirements(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        patch = str(item.get("patch") or "").strip()
        bc_type = str(item.get("type") or "").strip()
        if not patch or not bc_type:
            continue
        value = item.get("value")
        patch, patch_field = _strip_field_hint_from_patch_name(patch)
        field = patch_field or _field_hint_from_boundary_value(value)
        if field and field not in {"u", "velocity"}:
            continue
        cleaned: dict[str, Any] = {"patch": patch, "type": bc_type}
        if value is not None:
            text = str(value).strip()
            text = re.sub(r"(?:^|\s+)for\s+(?:u|velocity)\b", "", text, flags=re.IGNORECASE).strip()
            cleaned["value"] = text or None
        key = (patch.lower(), bc_type.lower(), cleaned.get("value"))
        if key in seen:
            continue
        seen.add(key)
        normalized.append(cleaned)
    return normalized


def _field_hint_from_boundary_value(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    match = re.search(r"\bfor\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", text)
    if not match:
        return None
    return match.group(1).lower()


def _strip_field_hint_from_patch_name(patch: str) -> tuple[str, str | None]:
    lowered = patch.lower()
    suffix_map = {
        "_velocity": "u",
        "_u": "u",
        "_pressure": "p",
        "_p": "p",
        "_nut": "nut",
        "_nutilda": "nutilda",
        "_k": "k",
        "_epsilon": "epsilon",
        "_omega": "omega",
    }
    for suffix, field in suffix_map.items():
        if lowered.endswith(suffix) and len(patch) > len(suffix):
            return patch[: -len(suffix)], field
    prefix_map = {
        "velocity_": "u",
        "u_": "u",
        "pressure_": "p",
        "p_": "p",
        "nut_": "nut",
        "nutilda_": "nutilda",
    }
    for prefix, field in prefix_map.items():
        if lowered.startswith(prefix) and len(patch) > len(prefix):
            return patch[len(prefix) :], field
    return patch, None


def _normalize_intent_edit_profile(user_requirement: str, payload: dict[str, Any]) -> dict[str, Any]:
    profile = payload.get("edit_profile") if isinstance(payload.get("edit_profile"), dict) else {}
    explicit = [
        item
        for item in profile.get("explicit_parameters", [])
        if isinstance(item, dict) and item.get("kind")
    ]
    mesh_names = [
        item
        for item in profile.get("mesh_coupled_names", [])
        if isinstance(item, dict) and item.get("kind") and item.get("name")
    ]
    text = user_requirement
    lowered = text.lower()
    solver_hint = str(payload.get("solver_hint") or "")
    text_solver = _explicit_solver_from_text(user_requirement)
    forbidden_solvers = _merge_forbidden_solvers(
        _forbidden_solvers_from_text(user_requirement),
        profile.get("forbidden_solvers", []),
    )
    solver_conflict = (
        {
            "text_solver": text_solver,
            "authoritative_solver": solver_hint,
            "policy": "solver_override_and_reference_case_are_authoritative",
        }
        if text_solver and solver_hint and text_solver.lower() != solver_hint.lower()
        else None
    )

    def add_parameter(kind: str, name: str, value: Any = None, source_text: str | None = None) -> None:
        item = {"kind": kind, "name": name}
        if value is not None:
            item["value"] = value
        if source_text:
            item["source_text"] = source_text
        key = (str(item["kind"]).lower(), str(item["name"]).lower(), str(item.get("value", "")).lower())
        existing = {
            (str(param.get("kind")).lower(), str(param.get("name")).lower(), str(param.get("value", "")).lower())
            for param in explicit
        }
        if key not in existing:
            explicit.append(item)

    def add_mesh_name(kind: str, name: str) -> None:
        cleaned = str(name).strip(" ,.;:()[]{}'\"")
        if not cleaned:
            return
        key = (kind.lower(), cleaned.lower())
        existing = {
            (str(item.get("kind")).lower(), str(item.get("name")).lower())
            for item in mesh_names
        }
        if key not in existing:
            mesh_names.append({"kind": kind, "name": cleaned})

    solver = payload.get("solver_hint")
    if solver:
        add_parameter("solver", "application", solver)
    runtime_controls = payload.get("runtime_controls") if isinstance(payload.get("runtime_controls"), dict) else {}
    for key, value in runtime_controls.items():
        if value is not None:
            add_parameter("runtime", str(key), value)
    for boundary in payload.get("boundary_requirements") or []:
        if isinstance(boundary, dict) and boundary.get("patch"):
            add_parameter("boundary", str(boundary["patch"]), boundary.get("type"))
            add_mesh_name("patch", str(boundary["patch"]))

    transonic_source = _transonic_source_text(text)
    if transonic_source:
        add_parameter("solver", "transonic", "true", transonic_source)

    gravity_match = re.search(
        '(?:gravity|g)\\s*(?:=|:|is|active|\u65b9\u5411|\u4e3a)?\\s*(?:\\(?\\s*)?'
        r"(-?[0-9]+(?:\.[0-9]+)?)\s*,?\s+(-?[0-9]+(?:\.[0-9]+)?)\s*,?\s+(-?[0-9]+(?:\.[0-9]+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if gravity_match or "gravity is active" in lowered or "\u91cd\u529b" in lowered:
        value = [float(item) for item in gravity_match.groups()] if gravity_match else None
        add_parameter("gravity", "g", value, gravity_match.group(0) if gravity_match else None)

    mrf_match = re.search(r"\b(?:cellZone|zone)\s+['\"]?([A-Za-z_][A-Za-z0-9_.-]*)['\"]?", text)
    omega_match = re.search(
        r"\b(?:omega|angular velocity|angular frequency)\s*(?:=|:|at|of)?\s*(-?[0-9]+(?:\.[0-9]+)?)",
        text,
        re.IGNORECASE,
    )
    amplitude_match = re.search(
        r"\bamplitude\s*(?:=|:|of)?\s*(-?[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]+)?)"
        r"(?:[^.;,\n]*?\b([xyz])[- ]direction)?",
        text,
        re.IGNORECASE,
    )
    if "mrf" in lowered or "multiple reference frame" in lowered or omega_match:
        motion_parts = []
        if amplitude_match:
            direction = amplitude_match.group(2) or ""
            motion_parts.append(
                f"amplitude {amplitude_match.group(1)}"
                + (f" {direction}-direction" if direction else "")
            )
        if omega_match:
            motion_parts.append(f"omega {omega_match.group(1)}")
        add_parameter(
            "mrf",
            "solidBody_motion" if amplitude_match else "MRFSource",
            " ".join(motion_parts) if amplitude_match else (omega_match.group(1) if omega_match else None),
        )
        if mrf_match:
            add_mesh_name("cellZone", mrf_match.group(1))
    for zone in re.findall(r"\b(?:rotor|stator|impeller)\b", text, flags=re.IGNORECASE):
        add_mesh_name("cellZone", zone)

    freestream_vector_match = re.search(
        r"\b(?:U_inf|Uinf|freestream\s+velocity|free[-_\s]*stream\s+velocity)\s*"
        r"(?:=|:|is)?\s*(?:uniform\s*)?"
        r"\(\s*(-?[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]+)?)\s+"
        r"(-?[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]+)?)\s+"
        r"(-?[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]+)?)\s*\)",
        text,
        flags=re.IGNORECASE,
    )
    if freestream_vector_match:
        add_parameter(
            "boundary",
            "freestream_velocity",
            f"({freestream_vector_match.group(1)} {freestream_vector_match.group(2)} {freestream_vector_match.group(3)})",
            freestream_vector_match.group(0),
        )

    for model in re.findall(r"\b(BinghamPlastic|Newtonian|nonNewtonian|HerschelBulkley|powerLaw)\b", text):
        add_parameter("rheology", "transportModel", model)
    for coeff in re.finditer(r"\b(BinghamCoeff|BinghamExponent|BinghamOffset|muMax|rho|nu)\s*(?:=|:)?\s*(-?[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]+)?)", text, flags=re.IGNORECASE):
        if coeff.group(1).lower() == "nu" and _looks_like_reynolds_formula_context(text, coeff.start(), coeff.end()):
            continue
        add_parameter("rheology", coeff.group(1), coeff.group(2), coeff.group(0))
    for phase in re.findall(r"\b(sludge|water|air|oil|gas|liquid|vapour|vapor)\b", text, flags=re.IGNORECASE):
        add_parameter("phase", phase, None)

    turbulence_match = re.search(
        r"\b(buoyantKEpsilon|k[-_\s]*epsilon|k[-_\s]*omega[-_\s]*SST|Spalart[-_\s]*Allmaras|LES|RAS)\b",
        text,
        re.IGNORECASE,
    )
    if turbulence_match:
        add_parameter("turbulence", "model", _normalize_turbulence_model_name(turbulence_match.group(1)))
    cg_match = re.search(r"\bCg\s*(?:=|set to|:)?\s*(-?[0-9]+(?:\.[0-9]+)?)", text, re.IGNORECASE)
    if cg_match:
        add_parameter("turbulence", "Cg", cg_match.group(1), cg_match.group(0))
    for item in _extract_initial_field_parameters(text):
        add_parameter("initial_field", item["name"], item["value"], item.get("source_text"))

    parameters = _filter_conflicted_explicit_parameters(explicit) if solver_conflict else explicit
    parameters = _normalize_solver_application_parameters(parameters, solver_hint, forbidden_solvers)
    return {
        "schema": "intent_edit_profile.v1",
        "source_requirement": user_requirement,
        "explicit_parameters": parameters,
        "mesh_coupled_names": mesh_names,
        **({"forbidden_solvers": forbidden_solvers} if forbidden_solvers else {}),
        **({"solver_conflict": solver_conflict} if solver_conflict else {}),
    }


def _merge_forbidden_solvers(*items: Any) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    known = {solver.lower(): solver for solver in _known_solver_patterns()}
    for item in items:
        values = item if isinstance(item, list) else [item]
        for value in values:
            if not isinstance(value, str):
                continue
            solver = known.get(value.strip().lower())
            if solver and solver.lower() not in seen:
                merged.append(solver)
                seen.add(solver.lower())
    return merged


def _transonic_source_text(text: str) -> str | None:
    if re.search(r"\btransonic\b", text, flags=re.IGNORECASE):
        return "transonic"
    mach = re.search(
        r"\bMach\s*(?:number\s*)?(?:=|:|of|is|at)?\s*([0-9]+(?:\.[0-9]+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if not mach:
        return None
    value = float(mach.group(1))
    if 0.75 <= value < 1.3:
        return mach.group(0)
    return None


def _normalize_turbulence_model_name(value: str) -> str:
    compact = re.sub(r"[-_\s]+", "", str(value).strip()).lower()
    mapping = {
        "buoyantkepsilon": "buoyantKEpsilon",
        "kepsilon": "kEpsilon",
        "komegasst": "kOmegaSST",
        "spalartallmaras": "SpalartAllmaras",
        "les": "LES",
        "ras": "RAS",
    }
    return mapping.get(compact, str(value).strip())


def _normalize_solver_application_parameters(
    explicit: list[dict[str, Any]],
    solver_hint: str,
    forbidden_solvers: list[str],
) -> list[dict[str, Any]]:
    forbidden_lower = {solver.lower() for solver in forbidden_solvers}
    solver_lower = solver_hint.lower()
    normalized: list[dict[str, Any]] = []
    seen_application = False
    for item in explicit:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        name = str(item.get("name") or "").lower()
        value = str(item.get("value") or "")
        if kind == "solver" and name == "application":
            value_lower = value.lower()
            if value_lower in forbidden_lower:
                continue
            if solver_lower and value_lower != solver_lower:
                continue
            if seen_application:
                continue
            normalized.append(item)
            seen_application = True
            continue
        normalized.append(item)
    return normalized


def _filter_conflicted_explicit_parameters(explicit: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for item in explicit:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        name = str(item.get("name") or "").lower()
        if kind == "solver" and name == "application":
            filtered.append(item)
    return filtered


_INITIAL_CONTEXT_RE = re.compile(
    r"\b(initiali[sz](?:e|es|ed|ing)?|initial|startup|start-up|internalField|initialField|"
    r"initial\s+fields?|startup\s+fields?|freestream\s+startup\s+fields?)\b",
    re.IGNORECASE,
)
_NUMBER_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_FIELD_ALIASES = {
    "p": "p",
    "pressure": "p",
    "T": "T",
    "temperature": "T",
    "U": "U",
    "velocity": "U",
    "k": "k",
    "epsilon": "epsilon",
    "omega": "omega",
    "nut": "nut",
    "nuTilda": "nuTilda",
    "nu_tilda": "nuTilda",
    "e": "e",
}


def _extract_initial_field_parameters(text: str) -> list[dict[str, str]]:
    """Extract explicit startup/internalField values without treating generic physics as fields."""

    results: list[dict[str, str]] = []

    def add(field: str, raw_value: str, start: int, end: int) -> None:
        canonical = _FIELD_ALIASES.get(field, field)
        value = _normalize_initial_field_value(canonical, raw_value)
        if not value:
            return
        source = text[max(0, start - 80) : min(len(text), end + 80)].strip()
        key = (canonical.lower(), value.lower())
        if key in {(item["name"].lower(), item["value"].lower()) for item in results}:
            return
        results.append({"name": canonical, "value": value, "source_text": source})

    shared_pattern = re.compile(
        rf"\b(?P<a>nuTilda|nut|k|epsilon|omega)\s+and\s+"
        rf"(?P<b>nuTilda|nut|k|epsilon|omega)\s+internalField\s+"
        rf"(?:about|approximately|around|~|=|:|of|set\s+to)?\s*(?P<value>{_NUMBER_RE})",
        re.IGNORECASE,
    )
    for match in shared_pattern.finditer(text):
        if not _has_initial_field_context(text, match.start(), match.end()):
            continue
        add(match.group("a"), match.group("value"), match.start(), match.end())
        add(match.group("b"), match.group("value"), match.start(), match.end())

    field_names = sorted(_FIELD_ALIASES, key=len, reverse=True)
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_])(?P<field>{'|'.join(re.escape(name) for name in field_names)})(?![A-Za-z0-9_])"
        rf"(?:\s+internalField)?\s*(?:=|:|is|set\s+to|about|approximately|around|~|of)\s*"
        rf"(?P<value>\([^)]{{1,120}}\)|{_NUMBER_RE})",
        re.IGNORECASE,
    )
    for match in pattern.finditer(text):
        if not _has_initial_field_context(text, match.start(), match.end()):
            continue
        field = match.group("field")
        if field.lower() == "omega" and _looks_like_angular_velocity_context(text, match.start(), match.end()):
            continue
        add(field, match.group("value"), match.start(), match.end())
    return results


def _has_initial_field_context(text: str, start: int, end: int) -> bool:
    window = text[max(0, start - 180) : min(len(text), end + 80)]
    return bool(_INITIAL_CONTEXT_RE.search(window))


def _looks_like_angular_velocity_context(text: str, start: int, end: int) -> bool:
    window = text[max(0, start - 80) : min(len(text), end + 80)].lower()
    return "angular velocity" in window or "angular frequency" in window or "mrf" in window


def _looks_like_reynolds_formula_context(text: str, start: int, end: int) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end].lower()
    return "re_l" in line or "reynolds" in line or "/ nu" in line


def _normalize_initial_field_value(field: str, raw_value: str) -> str | None:
    value = " ".join(str(raw_value).strip().split())
    if not value:
        return None
    if field == "U":
        if not (value.startswith("(") and value.endswith(")")):
            return None
        components = value[1:-1].split()
        if len(components) != 3:
            return None
        return f"uniform ({' '.join(components)})"
    if value.startswith("("):
        return None
    return f"uniform {value}"


def _extract_runtime_controls(text: str) -> dict[str, Any]:
    controls: dict[str, Any] = {}
    end_time = re.search('(?:endTime|\u7ed3\u675f\u65f6\u95f4|\u8ba1\u7b97\u5230)\\s*[:=]?\\s*([0-9]+(?:\\.[0-9]+)?)', text)
    delta_t = re.search('(?:deltaT|\u65f6\u95f4\u6b65\u957f)\\s*[:=]?\\s*([0-9]+(?:\\.[0-9]+)?)', text)
    if end_time:
        controls["endTime"] = float(end_time.group(1))
    if delta_t:
        controls["deltaT"] = float(delta_t.group(1))
    return controls
