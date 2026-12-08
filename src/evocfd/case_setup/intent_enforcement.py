from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.contracts import CaseIntent, MCPResult
from evocfd.mcp_server import MCPDispatcher
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import find_named_block, primitive_entry


_SCALAR_NUMBER_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


@dataclass(frozen=True)
class IntentPatch:
    relative_path: str
    key: str
    value: str
    source_parameter: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class IntentEnforcementResult:
    patches: list[IntentPatch]
    applied_patches: list[IntentPatch]
    results: list[MCPResult]
    diagnostics: list[dict[str, Any]]


def enforce_explicit_intent_parameters(
    *,
    dispatcher: MCPDispatcher,
    case_path: str | Path,
    intent: CaseIntent,
    trace_id: str | None = None,
) -> IntentEnforcementResult:
    """Patch reference-derived case entries with explicit user-specified values.

    This is intentionally deterministic and entry-level. The reference case may
    supply file structure, but explicit values extracted from the user's request
    have higher priority than inherited reference values.
    """

    patches, diagnostics = intent_parameter_patches(intent, case_path=case_path)
    results: list[MCPResult] = []
    applied_patches: list[IntentPatch] = []
    case_root = Path(case_path)
    for index, patch in enumerate(patches):
        if _current_entry_matches(case_root, patch):
            continue
        if not (case_root / patch.relative_path).is_file():
            continue
        applied_patches.append(patch)
        result = _dispatch_intent_patch(
            dispatcher=dispatcher,
            case_path=case_path,
            patch=patch,
            trace_id=trace_id,
            action_id=f"intent-enforcement:{index}:{patch.relative_path}:{patch.key}",
        )
        results.append(result)
        if result.status != "success":
            recovery_results = _try_recommended_prerequisite_then_retry(
                dispatcher=dispatcher,
                case_path=case_path,
                patch=patch,
                blocked_result=result,
                trace_id=trace_id,
                action_id_prefix=f"intent-enforcement:{index}",
            )
            results.extend(recovery_results)
            if recovery_results and recovery_results[-1].status == "success":
                continue
            diagnostics.extend(result.diagnostics)
            for recovery_result in recovery_results:
                if recovery_result.status != "success":
                    diagnostics.extend(recovery_result.diagnostics)
    return IntentEnforcementResult(patches=patches, applied_patches=applied_patches, results=results, diagnostics=diagnostics)


def _dispatch_intent_patch(
    *,
    dispatcher: MCPDispatcher,
    case_path: str | Path,
    patch: IntentPatch,
    trace_id: str | None,
    action_id: str,
) -> MCPResult:
    if patch.key.startswith("boundaryField/"):
        patch_name = patch.key.split("/", 1)[1].strip()
        return dispatcher.dispatch(
            "patch_boundary_field",
            {
                "case_path": str(case_path),
                "field_relative_path": patch.relative_path,
                "patch_name": patch_name,
                "patch_body": patch.value,
            },
            trace_id=trace_id,
            action_id=action_id,
        )
    return dispatcher.dispatch(
        "patch_dictionary_entry",
        {
            "case_path": str(case_path),
            "relative_path": patch.relative_path,
            "key": patch.key,
            "value": patch.value,
        },
        trace_id=trace_id,
        action_id=action_id,
    )


def _try_recommended_prerequisite_then_retry(
    *,
    dispatcher: MCPDispatcher,
    case_path: str | Path,
    patch: IntentPatch,
    blocked_result: MCPResult,
    trace_id: str | None,
    action_id_prefix: str,
) -> list[MCPResult]:
    tool_name = _recommended_deterministic_prerequisite(blocked_result)
    if not tool_name:
        return []
    prerequisite = dispatcher.dispatch(
        tool_name,
        {"case_path": str(case_path)},
        trace_id=trace_id,
        action_id=f"{action_id_prefix}:prerequisite:{tool_name}",
    )
    if prerequisite.status != "success":
        return [prerequisite]
    retry = _dispatch_intent_patch(
        dispatcher=dispatcher,
        case_path=case_path,
        patch=patch,
        trace_id=trace_id,
        action_id=f"{action_id_prefix}:retry:{patch.relative_path}:{patch.key}",
    )
    return [prerequisite, retry]


def _recommended_deterministic_prerequisite(result: MCPResult) -> str | None:
    for diagnostic in _result_diagnostics_and_findings(result):
        evidence = diagnostic.get("evidence") if isinstance(diagnostic, dict) else None
        recommended_tool = evidence.get("recommended_tool") if isinstance(evidence, dict) else None
        if recommended_tool in {"normalize_fvsolution_relaxation_factors_alias"}:
            return str(recommended_tool)
    return None


def _result_diagnostics_and_findings(result: MCPResult) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = [item for item in result.diagnostics if isinstance(item, dict)]
    artifacts = result.artifacts if isinstance(result.artifacts, dict) else {}
    findings = artifacts.get("findings")
    if isinstance(findings, list):
        items.extend(item for item in findings if isinstance(item, dict))
    return items


def intent_parameter_patches(
    intent: CaseIntent,
    *,
    case_path: str | Path | None = None,
) -> tuple[list[IntentPatch], list[dict[str, Any]]]:
    profile = intent.edit_profile if isinstance(intent.edit_profile, dict) else {}
    explicit = [item for item in profile.get("explicit_parameters", []) or [] if isinstance(item, dict)]
    patches: list[IntentPatch] = []
    diagnostics: list[dict[str, Any]] = []
    algorithm = _algorithm_from_solver(getattr(intent, "solver_hint", None))
    for item in explicit:
        mapped = _patches_for_parameter(
            item,
            case_path=Path(case_path) if case_path is not None else None,
            algorithm=algorithm,
        )
        if mapped:
            patches.extend(mapped)
        elif _should_report_unmapped_parameter(item):
            diagnostics.append(
                {
                    "type": "unmapped_explicit_intent_parameter",
                    "message": "No deterministic OpenFOAM entry mapping is available for this explicit user parameter.",
                    "parameter": item,
                }
            )
    patches.extend(_u_field_freestream_patches(intent, case_path=Path(case_path) if case_path is not None else None))
    patches.extend(_explicit_field_boundary_table_patches(intent, case_path=Path(case_path) if case_path is not None else None))
    return _deduplicate_patches(patches), diagnostics


def _patches_for_parameter(
    item: dict[str, Any],
    *,
    case_path: Path | None,
    algorithm: str | None,
) -> list[IntentPatch]:
    kind = str(item.get("kind") or "").strip().lower()
    name = str(item.get("name") or "").strip()
    value = item.get("value")
    if not kind or not name or value is None:
        return []
    lower_name = name.lower()
    if kind == "solver" and lower_name in {"application", "solver"}:
        return [_patch("system/controlDict", "application", str(value), item)]
    if kind == "solver":
        mapped = _solver_control_patch(name, value, item, algorithm=algorithm)
        if mapped:
            return mapped
    if kind == "runtime":
        return [_patch("system/controlDict", name, _format_scalar_value(value), item)]
    if kind == "gravity" and lower_name in {"g", "gravity"}:
        vector = _vector_value(value)
        if vector:
            return [_patch("constant/g", "value", vector, item)]
        return []
    if kind == "rheology":
        return _rheology_patches(name, value, item)
    if kind == "turbulence":
        return _turbulence_patches(name, value, item, case_path=case_path)
    if kind == "phase":
        return _initial_field_patches(name, value, item, case_path=case_path)
    if kind == "initial_field":
        return _initial_field_patches(name, value, item, case_path=case_path, allow_bare_name=True)
    if kind == "mrf":
        return _motion_patches(name, value, item)
    return []


def _u_field_freestream_patches(intent: CaseIntent, *, case_path: Path | None) -> list[IntentPatch]:
    if case_path is None:
        return []
    u_path = case_path / "0" / "U"
    if not u_path.is_file():
        return []
    vector = _explicit_freestream_velocity(intent)
    if vector is None or _is_zero_vector_literal(vector):
        return []
    try:
        text = read_text(u_path)
    except Exception:
        return []
    patches: list[IntentPatch] = []
    source = {
        "kind": "boundary",
        "name": "freestream_velocity",
        "value": vector,
        "source": "case_intent_explicit_velocity",
    }
    internal = primitive_entry(text, "internalField") or ""
    if not _velocity_literal_matches(internal, vector):
        patches.append(_patch("0/U", "internalField", f"uniform {vector}", source))
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return patches
    explicit_boundary_patches = _explicit_velocity_boundary_patches(intent, boundary.body, vector, source)
    if explicit_boundary_patches:
        patches.extend(explicit_boundary_patches)
        return patches
    for patch_name in _freestream_velocity_patch_names(intent, boundary.body):
        block = find_named_block(boundary.body, patch_name)
        if not block:
            continue
        patch_type = (_primitive_entry_inline_aware(block.body, "type") or "").strip()
        if patch_type in {"empty", "symmetryPlane", "wedge", "cyclic", "processor", "noSlip"}:
            continue
        value = _primitive_entry_inline_aware(block.body, "value") or ""
        freestream_value = _primitive_entry_inline_aware(block.body, "freestreamValue") or ""
        inlet_value = _primitive_entry_inline_aware(block.body, "inletValue") or ""
        if not any(_is_zero_vector_literal(candidate) for candidate in (value, freestream_value, inlet_value)):
            continue
        if patch_type == "freestreamVelocity":
            body = f"type            freestreamVelocity;\nfreestreamValue uniform {vector};\nvalue           uniform {vector};"
        elif patch_type == "freestream":
            body = (
                "type            freestream;\n"
                f"value           uniform {vector};\n"
                "freestreamBC\n"
                "{\n"
                "    type            fixedValue;\n"
                f"    value           uniform {vector};\n"
                "}"
            )
        else:
            body = f"type            fixedValue;\nvalue           uniform {vector};"
        patches.append(_patch("0/U", f"boundaryField/{patch_name}", body, source))
    return patches


_FIELD_LEVEL_ENFORCEMENT_FIELDS = {
    "U",
    "p",
    "T",
    "k",
    "epsilon",
    "omega",
    "nuTilda",
    "nut",
    "alphat",
}


def _explicit_field_boundary_table_patches(intent: CaseIntent, *, case_path: Path | None) -> list[IntentPatch]:
    if case_path is None:
        return []
    tables: dict[str, dict[str, Any]] = {}
    for source_text in _field_boundary_table_sources(intent):
        for field_name, table in _extract_explicit_field_tables(source_text).items():
            merged = tables.setdefault(field_name, {"boundaryField": {}})
            if table.get("internalField"):
                merged["internalField"] = table["internalField"]
            if isinstance(table.get("boundaryField"), dict):
                merged.setdefault("boundaryField", {}).update(table["boundaryField"])
    patches: list[IntentPatch] = []
    for field_name, table in tables.items():
        relative_path = f"0/{field_name}"
        field_path = case_path / relative_path
        if not field_path.is_file():
            continue
        try:
            field_text = read_text(field_path)
        except OSError:
            continue
        source = {
            "kind": "field_boundary_table",
            "name": field_name,
            "source": "case_intent_explicit_field_boundary_conditions",
        }
        internal_value = table.get("internalField")
        if isinstance(internal_value, str) and internal_value.strip():
            patches.append(_patch(relative_path, "internalField", internal_value, source))
        boundary = find_named_block(field_text, "boundaryField")
        if boundary is None:
            continue
        patch_bodies = table.get("boundaryField")
        if not isinstance(patch_bodies, dict):
            continue
        for patch_name, patch_body in patch_bodies.items():
            if not isinstance(patch_name, str) or not isinstance(patch_body, str):
                continue
            if find_named_block(boundary.body, patch_name) is None:
                continue
            patches.append(_patch(relative_path, f"boundaryField/{patch_name}", patch_body, source))
    return patches


def _field_boundary_table_sources(intent: CaseIntent) -> list[str]:
    profile = intent.edit_profile if isinstance(intent.edit_profile, dict) else {}
    sources = [
        getattr(intent, "description", "") or "",
        str(profile.get("source_requirement") or ""),
    ]
    deduped: list[str] = []
    for source in sources:
        if source and source not in deduped:
            deduped.append(source)
    return deduped


def _extract_explicit_field_tables(description: str) -> dict[str, dict[str, Any]]:
    tables: dict[str, dict[str, Any]] = {}
    current_field: str | None = None
    continuation_patch_names: list[str] = []
    for raw_line in str(description or "").splitlines():
        header = re.match(r"\s*[-*]\s+`0/(?P<field>[A-Za-z][\w.]*)`", raw_line)
        if header:
            candidate = _canonical_field_name(header.group("field"))
            current_field = candidate if candidate in _FIELD_LEVEL_ENFORCEMENT_FIELDS else None
            continuation_patch_names = []
            if current_field:
                tables.setdefault(current_field, {"boundaryField": {}})
            continue
        if not current_field:
            continue
        item = re.match(r"\s{2,}[-*]\s+(?P<body>.+?)\s*$", raw_line)
        if not item:
            entries = _field_table_continuation_entries(raw_line)
            if entries and continuation_patch_names:
                for patch_name in continuation_patch_names:
                    existing = tables[current_field]["boundaryField"].get(patch_name)
                    if isinstance(existing, str):
                        tables[current_field]["boundaryField"][patch_name] = _merge_boundary_body_entries(existing, entries)
            continue
        body = item.group("body").strip()
        continuation_patch_names = []
        if _field_table_line_is_internal(body):
            value = _field_table_internal_value(body, current_field)
            if value:
                tables[current_field]["internalField"] = value
            continue
        parsed = _field_table_boundary_line(body)
        if parsed:
            continuation_patch_names = list(parsed)
            for patch_name, patch_body in parsed.items():
                tables[current_field]["boundaryField"][patch_name] = patch_body
    return tables


def _field_table_line_is_internal(line: str) -> bool:
    prefix = line.split(":", 1)[0]
    return bool(re.search(r"\binternal\s+field\b|\binternalField\b", prefix, flags=re.IGNORECASE))


def _field_table_internal_value(line: str, field_name: str | None = None) -> str | None:
    suffix = line.split(":", 1)[1] if ":" in line else line
    for code in re.findall(r"`([^`]+)`", suffix):
        text = code.strip().rstrip(";")
        if field_name == "U" and re.match(r"^uniform\s*\([^)]*\)$", text, flags=re.IGNORECASE):
            return text
        normalized = _normalize_uniform_scalar_literal(code)
        if normalized:
            return normalized
    number = _first_number(suffix)
    return f"uniform {number}" if number is not None else None


def _field_table_boundary_line(line: str) -> dict[str, str]:
    if ":" not in line:
        return {}
    prefix, suffix = line.split(":", 1)
    patch_names = [
        item.strip()
        for item in re.findall(r"`([^`]+)`", prefix)
        if item.strip() and "/" not in item and item.strip().lower() not in {"internalfield", "internal field"}
    ]
    if not patch_names:
        return {}
    code_spans = [item.strip().rstrip(";") for item in re.findall(r"`([^`]+)`", suffix) if item.strip()]
    if not code_spans:
        return {}
    patch_type = code_spans[0]
    if not re.match(r"^[A-Za-z_][\w:.-]*$", patch_type):
        return {}
    entries = [_normalize_field_table_entry(item) for item in code_spans[1:]]
    entries = [item for item in entries if item]
    body = _format_explicit_boundary_body(patch_type, entries)
    return {patch_name: body for patch_name in patch_names}


def _field_table_continuation_entries(line: str) -> list[tuple[str, str]]:
    code_spans = [item.strip().rstrip(";") for item in re.findall(r"`([^`]+)`", str(line)) if item.strip()]
    entries = [_normalize_field_table_entry(item) for item in code_spans]
    return [item for item in entries if item]


def _merge_boundary_body_entries(body: str, entries: list[tuple[str, str]]) -> str:
    updated = body.rstrip()
    for key, value in entries:
        replacement = f"{key:<15} {value};"
        pattern = rf"(?m)^{re.escape(key)}\s+.*;$"
        if re.search(pattern, updated):
            updated = re.sub(pattern, replacement, updated)
        else:
            updated = f"{updated}\n{replacement}"
    return updated


def _normalize_uniform_scalar_literal(value: str) -> str | None:
    text = str(value).strip().rstrip(";")
    uniform = re.search(rf"\buniform\s+({_SCALAR_NUMBER_RE})\b", text, flags=re.IGNORECASE)
    if uniform:
        return f"uniform {uniform.group(1)}"
    number = _first_number(text)
    return f"uniform {number}" if number is not None else None


def _normalize_field_table_entry(value: str) -> tuple[str, str] | None:
    text = str(value).strip().rstrip(";")
    match = re.match(rf"(?P<key>[A-Za-z_][\w.-]*)\s+(?P<value>.+)", text)
    if not match:
        return None
    key = match.group("key")
    if key == "type":
        return None
    return key, match.group("value").strip()


def _format_explicit_boundary_body(patch_type: str, entries: list[tuple[str, str]]) -> str:
    lines = [f"type            {patch_type};"]
    for key, value in entries:
        lines.append(f"{key:<15} {value};")
    return "\n".join(lines)


def _explicit_velocity_boundary_patches(
    intent: CaseIntent,
    boundary_body: str,
    vector: str,
    source: dict[str, Any],
) -> list[IntentPatch]:
    patches: list[IntentPatch] = []
    for requirement in getattr(intent, "boundary_requirements", []) or []:
        if not isinstance(requirement, dict):
            continue
        patch_name = str(requirement.get("patch") or "").strip()
        if not patch_name or patch_name in {"plate_wall", "front_back", "symmetry"}:
            continue
        block = find_named_block(boundary_body, patch_name)
        if not block:
            continue
        current_type = (_primitive_entry_inline_aware(block.body, "type") or "").strip()
        body = _velocity_boundary_body_from_requirement(requirement, vector)
        if not body:
            continue
        if current_type in {"empty", "symmetryPlane", "wedge", "cyclic", "processor"}:
            continue
        patches.append(_patch("0/U", f"boundaryField/{patch_name}", body, source))
    return patches


def _velocity_boundary_body_from_requirement(requirement: dict[str, Any], vector: str) -> str | None:
    patch_type = str(requirement.get("type") or "").strip()
    value = requirement.get("value")
    explicit_vector = _vector_value(value) or vector
    normalized_type = patch_type.replace("_", "").replace("-", "").lower()
    if normalized_type == "fixedvalue":
        return f"type            fixedValue;\nvalue           uniform {explicit_vector};"
    if normalized_type == "pressureinletoutletvelocity":
        return (
            "type            pressureInletOutletVelocity;\n"
            f"value           uniform {explicit_vector};\n"
            f"inletValue      uniform {explicit_vector};"
        )
    if normalized_type in {"slip", "symmetryplane"}:
        return f"type            {patch_type};"
    if normalized_type in {"freestreamvelocity", "freestream"}:
        return f"type            {patch_type};\nvalue           uniform {explicit_vector};"
    if _vector_value(value):
        return f"type            fixedValue;\nvalue           uniform {explicit_vector};"
    return None


def _explicit_freestream_velocity(intent: CaseIntent) -> str | None:
    profile = intent.edit_profile if isinstance(intent.edit_profile, dict) else {}
    explicit = [item for item in profile.get("explicit_parameters", []) or [] if isinstance(item, dict)]
    candidates: list[Any] = []
    for item in explicit:
        name = str(item.get("name") or "").strip().lower()
        kind = str(item.get("kind") or "").strip().lower()
        if name in {"u_inf", "uinf", "freestream_velocity", "free_stream_velocity", "velocity"}:
            candidates.append(item.get("value"))
        elif kind == "boundary" and name in {"inlet", "freestream", "farfield"}:
            value = item.get("value")
            if _vector_value(value):
                candidates.append(value)
    for requirement in getattr(intent, "boundary_requirements", []) or []:
        if not isinstance(requirement, dict):
            continue
        patch = str(requirement.get("patch") or "").lower()
        value = requirement.get("value")
        if any(token in patch for token in ("inlet", "freestream", "farfield", "top")):
            candidates.append(value)
    candidates.append(getattr(intent, "description", ""))
    for candidate in candidates:
        vector = _vector_value(candidate)
        if vector and not _is_zero_vector_literal(vector):
            return vector
    return None


def _freestream_velocity_patch_names(intent: CaseIntent, boundary_body: str) -> list[str]:
    names: list[str] = []
    for requirement in getattr(intent, "boundary_requirements", []) or []:
        if not isinstance(requirement, dict):
            continue
        patch = str(requirement.get("patch") or "").strip()
        patch_type = str(requirement.get("type") or "").lower()
        if not patch or patch in {"plate_wall", "front_back", "symmetry"}:
            continue
        patch_signal = patch.lower()
        if any(token in patch_signal for token in ("inlet", "freestream", "farfield", "top")) or any(
            token in patch_type for token in ("fixedvalue", "freestream", "slip")
        ):
            names.append(patch)
    for block_match in re.finditer(r"(?m)^[ \t]*([A-Za-z_][\w.-]*)[ \t]*(?:\r?\n[ \t]*)?\{", boundary_body):
        patch = block_match.group(1)
        lower = patch.lower()
        if any(token in lower for token in ("inlet", "freestream", "farfield", "free_stream", "top")):
            names.append(patch)
    deduped: list[str] = []
    for name in names:
        if name not in deduped:
            deduped.append(name)
    return deduped


def _is_zero_vector_literal(value: object) -> bool:
    text = str(value or "").strip().lower()
    match = re.search(r"(?:uniform\s*)?\(\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*\)", text)
    if not match:
        return False
    try:
        return all(abs(float(item)) < 1e-30 for item in match.groups())
    except ValueError:
        return False


def _velocity_literal_matches(value: object, vector: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    expected = _vector_components(vector)
    actual = _vector_components(text)
    if actual is not None:
        return _same_vector_components(actual, expected)
    if text.lower().startswith("nonuniform"):
        first_vector = re.search(
            r"\(\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*\)",
            text,
            flags=re.IGNORECASE,
        )
        if first_vector:
            return _same_vector_components(tuple(float(item) for item in first_vector.groups()), expected)
    return False


def _vector_components(value: object) -> tuple[float, float, float] | None:
    match = re.search(
        r"(?:uniform\s*)?\(\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s+(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*\)",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    try:
        return tuple(float(item) for item in match.groups())  # type: ignore[return-value]
    except ValueError:
        return None


def _same_vector_components(left: tuple[float, float, float] | None, right: tuple[float, float, float] | None) -> bool:
    if left is None or right is None:
        return False
    return all(abs(a - b) <= 1e-12 * max(1.0, abs(b)) for a, b in zip(left, right))


def _primitive_entry_inline_aware(text: str, key: str) -> str | None:
    value = primitive_entry(text, key)
    if value is not None:
        return value
    match = re.search(rf"(?:^|;)\s*{re.escape(key)}\s+([^;]+);", text, flags=re.IGNORECASE | re.MULTILINE)
    return match.group(1).strip() if match else None


def _solver_control_patch(
    name: str,
    value: Any,
    item: dict[str, Any],
    *,
    algorithm: str | None,
) -> list[IntentPatch]:
    lower_name = name.lower()
    compact_name = re.sub(r"[^a-z0-9]+", "", lower_name)
    block = "PIMPLE" if "pimple" in lower_name else "PISO" if "piso" in lower_name else "SIMPLE" if "simple" in lower_name else ""
    if not block:
        block = algorithm or ""
    if not block:
        if lower_name == "pressure_solver":
            return _solver_spec_patches("solvers/p", value, item)
        return []
    if lower_name == "transonic":
        return [_patch("system/fvSolution", f"{block}/transonic", _format_bool_value(value), item)]
    corrector_patches = _compound_corrector_patches(block, name, value, item)
    if corrector_patches:
        return corrector_patches
    if "nonorthogonal" in compact_name:
        entry = "nNonOrthogonalCorrectors"
        if str(value).strip().lower() in {"disabled", "disable", "off", "false", "no"}:
            value = "0"
    elif "outer" in lower_name:
        entry = "nOuterCorrectors"
    elif "pressurecorrector" in compact_name:
        entry = "nCorrectors"
    elif "corrector" in lower_name:
        entry = "nCorrectors"
    elif lower_name == "pressure_solver":
        return _solver_spec_patches("solvers/p", value, item)
    elif lower_name == "flux_scheme" and "uncorrected" in str(value).lower() and block in {"PIMPLE", "PISO"}:
        return [_patch("system/fvSolution", f"{block}/correctPhi", "no", item)]
    else:
        return []
    return [_patch("system/fvSolution", f"{block}/{entry}", _format_scalar_value(value), item)]


def _compound_corrector_patches(block: str, name: str, value: Any, item: dict[str, Any]) -> list[IntentPatch]:
    text = f"{name} {value}".lower()
    if "corrector" not in text:
        return []
    patches: list[IntentPatch] = []
    pressure = re.search(r"(\d+)\s+(?:pressure\s+)?correctors?", text)
    if pressure:
        patches.append(_patch("system/fvSolution", f"{block}/nCorrectors", pressure.group(1), item))
    outer = re.search(r"(\d+)\s+outer\s+correctors?", text)
    if outer:
        patches.append(_patch("system/fvSolution", f"{block}/nOuterCorrectors", outer.group(1), item))
    non_orthogonal = re.search(r"(\d+)\s+non[-_\s]*orthogonal\s+correctors?", text)
    if non_orthogonal:
        patches.append(_patch("system/fvSolution", f"{block}/nNonOrthogonalCorrectors", non_orthogonal.group(1), item))
    return patches


def _solver_spec_patches(path: str, value: Any, item: dict[str, Any]) -> list[IntentPatch]:
    text = str(value)
    patches: list[IntentPatch] = []
    for solver in ("GAMG", "smoothSolver", "PCG", "PBiCGStab", "diagonalSolver"):
        if solver.lower() in text.lower():
            patches.append(_patch("system/fvSolution", f"{path}/solver", solver, item))
            break
    tolerance = re.search(r"\btolerance\s+(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)", text, flags=re.IGNORECASE)
    if tolerance:
        patches.append(_patch("system/fvSolution", f"{path}/tolerance", tolerance.group(1), item))
    return patches


def _rheology_patches(name: str, value: Any, item: dict[str, Any]) -> list[IntentPatch]:
    lower_name = name.lower()
    if lower_name == "kinematic_viscosity":
        numeric = _first_number(value)
        return [_patch("constant/transportProperties", "nu", numeric, item)] if numeric else []
    if lower_name in {
        "transportmodel",
        "nu",
        "rho",
        "binghamcoeff",
        "binghamexponent",
        "binghamoffset",
        "mumax",
    }:
        return [_patch("constant/transportProperties", name, _format_scalar_value(value), item)]
    if lower_name == "fluid_type":
        return [_patch("constant/transportProperties", "transportModel", str(value), item)]
    return []


def _turbulence_patches(
    name: str,
    value: Any,
    item: dict[str, Any],
    *,
    case_path: Path | None,
) -> list[IntentPatch]:
    lower_name = name.lower()
    if lower_name.endswith("_initial"):
        field_name = name[: -len("_initial")]
        return _initial_field_patches(field_name, value, item, case_path=case_path)
    if lower_name in {"model", "rasmodel", "k_epsilon", "kepsilon", "k-epsilon"}:
        model = _normalize_turbulence_model(str(value))
        if lower_name in {"k_epsilon", "kepsilon", "k-epsilon"} and model == str(value).strip():
            model = "kEpsilon"
        target_files = _turbulence_dictionary_targets(case_path)
        if model in {"LES", "laminar"}:
            return [_patch(rel, "simulationType", model, item) for rel in target_files]
        patches: list[IntentPatch] = []
        for rel in target_files:
            patches.append(_patch(rel, "simulationType", "RAS", item))
            patches.append(_patch(rel, "RAS/RASModel", model, item))
        return patches
    if lower_name == "cg":
        return [_patch("constant/turbulenceProperties", "RAS/Cg", _format_scalar_value(value), item)]
    return []


def _initial_field_patches(
    name: str,
    value: Any,
    item: dict[str, Any],
    *,
    case_path: Path | None,
    allow_bare_name: bool = False,
) -> list[IntentPatch]:
    lower_name = name.lower()
    field_name = ""
    if lower_name.startswith("initial_"):
        field_name = name[len("initial_") :]
    elif lower_name.endswith("_initial"):
        field_name = name[: -len("_initial")]
    elif allow_bare_name or (case_path is not None and (case_path / "0" / name).is_file()):
        field_name = name
    if not field_name:
        return []
    field_name = _canonical_field_name(field_name)
    field_value = _initial_internal_field_value(field_name, value)
    if not field_value:
        return []
    return [_patch(f"0/{field_name}", "internalField", f"uniform {field_value}", item)]


def _motion_patches(name: str, value: Any, item: dict[str, Any]) -> list[IntentPatch]:
    text = f"{name} {value}"
    patches: list[IntentPatch] = []
    amplitude = _amplitude_vector(text)
    omega = _omega_value(text)
    if amplitude:
        patches.append(_patch("constant/dynamicMeshDict", "amplitude", amplitude, item))
    if omega:
        patches.append(_patch("constant/dynamicMeshDict", "omega", omega, item))
    return patches


def _amplitude_vector(text: str) -> str | None:
    vector_match = re.search(
        r"\bamplitude\b[^\(\-\d]*(\(\s*-?\d+(?:\.\d+)?(?:e[-+]?\d+)?\s+"
        r"-?\d+(?:\.\d+)?(?:e[-+]?\d+)?\s+-?\d+(?:\.\d+)?(?:e[-+]?\d+)?\s*\))",
        text,
        flags=re.IGNORECASE,
    )
    if vector_match:
        return vector_match.group(1)
    scalar_match = re.search(
        r"\bamplitude\b(?:\s+of|\s*=|\s*:)?\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if not scalar_match:
        return None
    scalar = scalar_match.group(1)
    direction = _direction_axis(text) or "y"
    components = {"x": "0", "y": "0", "z": "0"}
    components[direction] = scalar
    return f"({components['x']} {components['y']} {components['z']})"


def _omega_value(text: str) -> str | None:
    patterns = [
        r"\bomega\b(?:\s*=|\s*:|\s+of)?\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)",
        r"\bangular\s+frequency\b(?:\s*=|\s*:|\s+of)?\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)",
        r"\bangular\s+velocity\b(?:\s*=|\s*:|\s+of)?\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _direction_axis(text: str) -> str | None:
    lowered = text.lower()
    if re.search(r"\bx[- ]direction\b|\bin\s+x\b", lowered):
        return "x"
    if re.search(r"\by[- ]direction\b|\bin\s+y\b", lowered):
        return "y"
    if re.search(r"\bz[- ]direction\b|\bin\s+z\b", lowered):
        return "z"
    return None


def _vector_value(value: Any) -> str | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return f"({_format_scalar_value(value[0])} {_format_scalar_value(value[1])} {_format_scalar_value(value[2])})"
    text = str(value)
    match = re.search(
        rf"\(\s*({_SCALAR_NUMBER_RE})\s+({_SCALAR_NUMBER_RE})\s+({_SCALAR_NUMBER_RE})\s*\)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return f"({match.group(1)} {match.group(2)} {match.group(3)})"
    return None


def _initial_internal_field_value(field_name: str, value: Any) -> str | None:
    if field_name == "U":
        vector = _vector_value(value)
        if vector:
            return vector
        text = str(value).strip().lower()
        if text in {"zero", "none", "0", "0 vector", "zero vector"}:
            return "(0 0 0)"
    return _first_number(value)


def _first_number(value: Any) -> str | None:
    if isinstance(value, (int, float)):
        return _format_scalar_value(value)
    if str(value).strip().lower() in {"zero", "none", "0 vector", "zero vector"}:
        return "0"
    match = re.search(_SCALAR_NUMBER_RE, str(value), flags=re.IGNORECASE)
    return match.group(0) if match else None


def _canonical_field_name(name: str) -> str:
    lower = name.strip().lower()
    return {
        "velocity": "U",
        "u": "U",
        "pressure": "p",
    }.get(lower, name)


def _format_scalar_value(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    return str(value).strip()


def _format_bool_value(value: Any) -> str:
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return "true"
    if text in {"0", "false", "no", "off"}:
        return "false"
    return str(value).strip()


def _normalize_turbulence_model(value: str) -> str:
    compact = value.strip().replace("-", "").replace("_", "").lower()
    mapping = {
        "kepsilon": "kEpsilon",
        "komega": "kOmega",
        "komegasst": "kOmegaSST",
        "spalartallmaras": "SpalartAllmaras",
        "les": "LES",
        "laminar": "laminar",
        "ras": "kEpsilon",
    }
    return mapping.get(compact, value.strip())


def _turbulence_dictionary_targets(case_path: Path | None) -> list[str]:
    candidates = ["constant/turbulenceProperties", "constant/momentumTransport"]
    if case_path is None:
        return [candidates[0]]
    existing = [rel for rel in candidates if (case_path / rel).is_file()]
    return existing or [candidates[0]]


def _patch(relative_path: str, key: str, value: str, source: dict[str, Any]) -> IntentPatch:
    return IntentPatch(relative_path=relative_path, key=key, value=value, source_parameter=dict(source))


def _has_concrete_value(item: dict[str, Any]) -> bool:
    value = item.get("value")
    return value is not None and str(value).strip() != ""


def _should_report_unmapped_parameter(item: dict[str, Any]) -> bool:
    if not _has_concrete_value(item):
        return False
    kind = str(item.get("kind") or "").strip().lower()
    name = str(item.get("name") or "").strip().lower()
    if kind in {"boundary"}:
        return False
    if kind == "turbulence" and name in {"wall_functions", "wallfunctions"}:
        return False
    if kind == "solver" and name in {"velocity_turbulence_solver"}:
        return False
    return True


def _algorithm_from_solver(solver: Any) -> str | None:
    text = str(solver or "").lower()
    if "pimple" in text:
        return "PIMPLE"
    if "piso" in text:
        return "PISO"
    if "simple" in text:
        return "SIMPLE"
    return None


def _deduplicate_patches(patches: list[IntentPatch]) -> list[IntentPatch]:
    deduped: dict[tuple[str, str], IntentPatch] = {}
    for patch in patches:
        key = (patch.relative_path, patch.key)
        existing = deduped.get(key)
        deduped[key] = _preferred_duplicate_patch(existing, patch) if existing else patch
    return list(deduped.values())


def _preferred_duplicate_patch(existing: IntentPatch, candidate: IntentPatch) -> IntentPatch:
    if existing.relative_path == "constant/transportProperties" and existing.key.lower() == "nu":
        return _preferred_viscosity_patch(existing, candidate)
    return candidate


def _preferred_viscosity_patch(left: IntentPatch, right: IntentPatch) -> IntentPatch:
    left_score = _viscosity_patch_score(left)
    right_score = _viscosity_patch_score(right)
    if right_score > left_score:
        return right
    return left


def _viscosity_patch_score(patch: IntentPatch) -> tuple[int, int, int]:
    text = str(patch.value).strip()
    score_scientific = int(bool(re.search(r"e[-+]?\d+", text, flags=re.IGNORECASE)))
    try:
        numeric = float(text)
    except ValueError:
        numeric = float("nan")
    score_physical_scale = int(numeric > 0 and numeric < 1)
    source = patch.source_parameter if isinstance(patch.source_parameter, dict) else {}
    source_text = str(source.get("source_text") or source.get("value") or "")
    score_source_mentions_nu = int(bool(re.search(r"\bnu\b|viscos", source_text, flags=re.IGNORECASE)))
    return (score_scientific + score_physical_scale, score_source_mentions_nu, -len(text))


def _current_entry_matches(case_path: Path, patch: IntentPatch) -> bool:
    path = case_path / patch.relative_path
    if not path.is_file():
        return False
    try:
        text = read_text(path)
    except OSError:
        return False
    if patch.key.startswith("boundaryField/"):
        patch_name = patch.key.split("/", 1)[1].strip()
        boundary = find_named_block(text, "boundaryField")
        block = find_named_block(boundary.body, patch_name) if boundary else None
        if block is None:
            return False
        return _normalize_boundary_body(block.body) == _normalize_boundary_body(patch.value)
    current = _nested_primitive_entry(text, patch.key)
    if current is None:
        return False
    return _normalize_compare_value(current) == _normalize_compare_value(patch.value)


def _nested_primitive_entry(text: str, key: str) -> str | None:
    parts = [part for part in str(key).split("/") if part]
    if not parts:
        return None
    body = text
    for block_name in parts[:-1]:
        block = find_named_block(body, block_name)
        if block is None:
            return None
        body = block.body
    return primitive_entry(body, parts[-1])


def _normalize_compare_value(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip().rstrip(";"))


def _normalize_boundary_body(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip().rstrip(";"))
