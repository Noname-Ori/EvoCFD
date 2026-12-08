from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from evocfd.contracts import MCPResult, ValidationFinding

from .boundary_semantics import (
    field_patch_type_allowed_for_mesh,
    field_uses_set_constraint_types,
    implicit_constraint_patches,
    is_constraint_patch_type,
    required_field_patch_type,
)
from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path
from .control_functions import inspect_control_dict_functions
from .field_includes import case_local_include_graph, expand_field_local_includes, field_local_include_patch_sources
from .field_dimension_contracts import (
    case_field_contract_violations,
    has_perfect_gas_thermo,
    pressure_dimension_family,
    uniform_scalar_internal_field,
)
from .rans_model_contracts import rans_model_contract
from .thermophysical_contracts import (
    perfect_gas_sensible_internal_energy_mismatch,
    perfect_gas_sensible_internal_energy_state,
)
from .foam_dict import (
    find_named_block,
    named_blocks,
    parse_boundary_field,
    parse_boundary_file,
    primitive_entries,
    primitive_entry,
    strip_foam_comments,
)

REQUIRED_SYSTEM_FILES = ("controlDict", "fvSchemes", "fvSolution")
STATIC_VALIDATION_ABLATION_ENV = "EVO_CFD_DISABLE_STATIC_VALIDATION"


def static_validation_disabled_by_ablation() -> bool:
    return os.environ.get(STATIC_VALIDATION_ABLATION_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def static_validation_skipped_result(
    tool_name: str,
    action_id: str,
    *,
    extra_artifacts: dict[str, Any] | None = None,
) -> MCPResult:
    artifacts: dict[str, Any] = {
        "findings": [],
        "ablation": {
            "disabled": True,
            "env": STATIC_VALIDATION_ABLATION_ENV,
        },
    }
    if extra_artifacts:
        artifacts.update(extra_artifacts)
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="success",
        artifacts=artifacts,
        diagnostics=[
            {
                "type": f"{tool_name}_disabled_by_ablation",
                "message": f"{tool_name} was requested but skipped for the no-static-validation ablation run.",
            }
        ],
    )


def validate_case_static(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "validate_case_static"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    if static_validation_disabled_by_ablation():
        return static_validation_skipped_result(tool_name, action_id)
    try:
        root = resolve_case_path(case_path)
        findings = _required_file_findings(root)
        findings.extend(_setfields_target_field_findings(root))
        findings.extend(_missing_local_include_findings(root))
        findings.extend(_dictionary_sanity_findings(root))
        findings.extend(_control_dict_function_findings(root))
        findings.extend(_fvoptions_zone_findings(root))
        findings.extend(_fvoptions_porosity_model_findings(root))
        findings.extend(_fvoptions_porosity_layout_findings(root))
        findings.extend(_fvschemes_local_blended_findings(root))
        findings.extend(_stale_refinement_level_findings(root))
        findings.extend(_field_dimension_contract_findings(root))
        findings.extend(_thermal_shell_initial_field_findings(root))
        findings.extend(_fvdom_initial_field_findings(root))
        findings.extend(_turbulence_dictionary_consistency_findings(root))
        findings.extend(_phase_turbulence_initial_field_findings(root))
        findings.extend(_single_phase_model_initial_field_findings(root))
        findings.extend(_turbulence_initial_value_findings(root))
        findings.extend(_absolute_pressure_findings(root))
        findings.extend(_positive_temperature_findings(root))
        findings.extend(_fvsolution_pressure_control_findings(root))
        findings.extend(_fvsolution_final_solver_findings(root))
        findings.extend(_fvsolution_solver_compatibility_findings(root))
        findings.extend(_turbulence_transport_numerics_findings(root))
        findings.extend(_thermophysical_energy_consistency_findings(root))
        findings.extend(_thermophysical_field_consistency_findings(root))
        findings.extend(_compressible_alphat_wall_function_findings(root))
        findings.extend(_dynamic_mesh_legality_findings(root))
        findings.extend(_phase_mean_velocity_legality_findings(root))
        mesh_patches = _mesh_patches(root, findings)
        findings.extend(_field_boundary_findings(root, mesh_patches))
        status = "failed" if any(item.severity == "fatal" for item in findings) else "success"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={"findings": [item.model_dump(mode="json") for item in findings]},
            diagnostics=[
                item.model_dump(mode="json") for item in findings if item.severity == "fatal"
            ],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def validate_case_modification_legality(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "validate_case_modification_legality"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    if static_validation_disabled_by_ablation():
        return static_validation_skipped_result(tool_name, action_id)
    try:
        root = resolve_case_path(case_path)
        static = validate_case_static(root)
        findings = [
            ValidationFinding.model_validate(item)
            for item in static.artifacts.get("findings", [])
        ]
        status = "failed" if any(item.severity == "fatal" for item in findings) else "success"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={"findings": [item.model_dump(mode="json") for item in findings]},
            diagnostics=[item.model_dump(mode="json") for item in findings if item.severity == "fatal"],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def validate_openfoam_file_content(
    case_path: str | Path,
    relative_path: str | Path,
    content: str,
    *,
    enforce_mesh_coverage: bool = True,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "validate_openfoam_file_content"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    if static_validation_disabled_by_ablation():
        return static_validation_skipped_result(
            tool_name,
            action_id,
            extra_artifacts={"relative_path": Path(relative_path).as_posix()},
        )
    try:
        root = resolve_case_path(case_path)
        rel = Path(relative_path).as_posix()
        findings = _openfoam_file_content_findings(root, rel, content, enforce_mesh_coverage=enforce_mesh_coverage)
        status = "failed" if any(item.severity == "fatal" for item in findings) else "success"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={"findings": [item.model_dump(mode="json") for item in findings]},
            diagnostics=[item.model_dump(mode="json") for item in findings if item.severity == "fatal"],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _required_file_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for name in REQUIRED_SYSTEM_FILES:
        rel = f"system/{name}"
        if not (root / rel).is_file():
            findings.append(
                ValidationFinding(
                    type="missing_file",
                    severity="fatal",
                    file=rel,
                    message=f"required OpenFOAM system file is missing: {rel}",
                )
            )
    if find_mesh_boundary_file(root) is None:
        findings.append(
            ValidationFinding(
                type="missing_file",
                severity="fatal",
                file="constant/polyMesh/boundary",
                message="mesh boundary file is missing",
            )
        )
    if not (root / "0").is_dir():
        findings.append(
            ValidationFinding(
                type="missing_initial_fields",
                severity="warn",
                file="0",
                message="initial field directory is missing",
            )
        )
    application = _control_application(root)
    if _application_requires_thermophysical_properties(application) and not (
        root / "constant" / "thermophysicalProperties"
    ).is_file():
        findings.append(
            ValidationFinding(
                type="missing_thermophysical_properties_for_compressible_solver",
                severity="fatal",
                file="constant/thermophysicalProperties",
                location="system/controlDict/application",
                message=(
                    f"{application} requires constant/thermophysicalProperties before the solver can start"
                ),
                evidence={
                    "application": application,
                    "missing_file": "constant/thermophysicalProperties",
                    "static_confidence": "OpenFOAM_compressible_solver_thermo_contract",
                },
            )
        )
    return findings


def _application_requires_thermophysical_properties(application: str | None) -> bool:
    if not application:
        return False
    if re.fullmatch(r"(?:over)?rho[A-Za-z0-9]*Foam", application):
        return True
    return application in {
        "buoyantPimpleFoam",
        "buoyantSimpleFoam",
        "compressibleInterFoam",
        "compressibleInterIsoFoam",
        "sonicFoam",
    }


def _setfields_target_field_findings(root: Path) -> list[ValidationFinding]:
    setfields_path = root / "system" / "setFieldsDict"
    if not setfields_path.is_file():
        return []
    text = strip_foam_comments(read_text(setfields_path))
    field_entries = re.findall(
        r"(?m)^\s*vol(?:Scalar|Vector|Tensor|SymmTensor|SphericalTensor)FieldValue\s+([A-Za-z_][\w.\-]*)\b",
        text,
    )
    missing = sorted({field for field in field_entries if not (root / "0" / field).is_file()})
    if not missing:
        return []
    return [
        ValidationFinding(
            type="setfields_missing_target_field",
            severity="fatal",
            file="system/setFieldsDict",
            location="fieldValues",
            message="setFieldsDict assigns values to volFields that are not present in the 0 directory",
            evidence={
                "missing_fields": [f"0/{field}" for field in missing],
                "target_fields": sorted(set(field_entries)),
                "static_confidence": "OpenFOAM_setFields_requires_existing_volField",
            },
        )
    ]


def _openfoam_file_content_findings(
    root: Path,
    rel: str,
    text: str,
    *,
    enforce_mesh_coverage: bool,
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    if any(char in text for char in ("\u00a0", "\u2007", "\u202f", "\u3000")) or "\ufffd" in text:
        findings.append(
            ValidationFinding(
                type="dictionary_text_encoding_risk",
                severity="fatal",
                file=rel,
                message=f"OpenFOAM dictionary content contains non-ASCII spacing or mojibake characters: {rel}",
            )
        )
    findings.extend(_line_continuation_artifact_findings(rel, text))
    findings.extend(_json_syntax_artifact_findings(rel, text))
    findings.extend(_brace_balance_findings(rel, text))
    findings.extend(_anonymous_nested_block_findings(rel, text))
    findings.extend(_openfoam_parser_syntax_findings(rel, text))
    findings.extend(_thermophysical_properties_findings(root, rel, text))
    findings.extend(_reacting_chemistry_file_findings(root, rel, text))
    for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.\-]*(?:/[A-Za-z_][\w.\-]*)+)\s*\{", text):
        findings.append(
            ValidationFinding(
                type="dictionary_block_path_literal",
                severity="fatal",
                file=rel,
                location=match.group(1),
                message=(
                    "dictionary content contains a literal slash-delimited block name; "
                    "use nested dictionary blocks instead"
                ),
            )
        )
    findings.extend(_dictionary_macro_alias_findings(rel, text))
    for block in named_blocks(text):
        nested_same = find_named_block(block.body, block.name)
        if nested_same:
            findings.append(
                ValidationFinding(
                    type="dictionary_redundant_nested_block",
                    severity="fatal",
                    file=rel,
                    location=block.name,
                    message=f"dictionary block {block.name} contains a redundant nested {block.name} block",
                )
            )

    if _looks_like_initial_field(rel, text):
        boundary = parse_boundary_field(text)
        if not boundary:
            findings.append(
                ValidationFinding(
                    type="missing_boundary_field",
                    severity="fatal",
                    file=rel,
                    message=f"initial field content has no parseable boundaryField: {rel}",
                )
            )
            return findings
        findings.extend(_internal_field_syntax_findings(rel, text))
        mesh_findings: list[ValidationFinding] = []
        mesh_patches = _mesh_patches(root, mesh_findings)
        findings.extend(mesh_findings)
        mesh_patch_names = set(mesh_patches)
        if mesh_patch_names and enforce_mesh_coverage:
            implicit_patches = implicit_constraint_patches(mesh_patches, text)
            missing = sorted(
                patch_name
                for patch_name in mesh_patch_names
                if patch_name not in implicit_patches and not _is_patch_covered(patch_name, boundary)
            )
            extra = sorted(
                patch_name
                for patch_name in boundary
                if not _boundary_entry_matches_mesh_patch(patch_name, mesh_patch_names)
            )
            if missing:
                findings.append(
                    ValidationFinding(
                        type="boundary_field_inconsistent",
                        severity="fatal",
                        file=rel,
                        location="boundaryField",
                        message=f"field content is missing mesh patches: {', '.join(missing)}",
                        evidence={"missing_patches": missing},
                    )
                )
            if extra:
                findings.append(
                    ValidationFinding(
                        type="boundary_field_inconsistent",
                        severity="warn",
                        file=rel,
                        location="boundaryField",
                        message=f"field content contains patches not present in mesh: {', '.join(extra)}",
                        evidence={"extra_patches": extra},
                    )
                )
        if mesh_patch_names:
            findings.extend(_patch_type_compatibility_findings(rel, boundary, mesh_patches))
            findings.extend(_constraint_patch_duplicate_with_include_findings(rel, text, boundary, mesh_patches))
        findings.extend(_anonymous_nested_patch_body_findings(rel, text))
        findings.extend(_patch_value_entry_findings(rel, text))
        findings.extend(_boundary_condition_semantics_findings(rel, text))
        findings.extend(_cyclic_acmi_nonoverlap_order_findings(root, rel, text, boundary))
    return findings


def _field_dimension_contract_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for violation in case_field_contract_violations(root):
        findings.append(
            ValidationFinding(
                type="field_dimension_contract_mismatch",
                severity="fatal",
                message=(
                    f"{violation['relative_path']} dimensions {violation['current_dimensions']} conflict with "
                    f"the deterministic contract {violation['contract_dimensions']}"
                ),
                file=violation["relative_path"],
                location="dimensions",
                evidence={
                    **violation,
                    "pressure_dimension_family": pressure_dimension_family(root),
                    "recommended_tool": "reconcile_case_field_dimensions",
                },
            )
        )
    return findings


def _missing_local_include_findings(root: Path) -> list[ValidationFinding]:
    graph = case_local_include_graph(root)
    findings: list[ValidationFinding] = []
    for source, deps in sorted((graph.get("files") or {}).items()):
        if str(source).endswith(".bak"):
            continue
        if not isinstance(deps, list):
            continue
        for dep in deps:
            if not isinstance(dep, dict) or dep.get("status") != "missing":
                continue
            include_name = str(dep.get("include") or "")
            findings.append(
                ValidationFinding(
                    type="local_include_file_missing",
                    severity="fatal",
                    file=str(source),
                    location=f"#include {include_name}",
                    message=(
                        f"{source} includes local file {include_name!r}, but the include target is missing"
                    ),
                    evidence={
                        "include": include_name,
                        "resolved_relative_path": dep.get("resolved_relative_path"),
                        "source_relative_path": source,
                        "recommended_tool": "materialize_openfoam_include_file",
                    },
                )
            )
    return findings


def _absolute_pressure_findings(root: Path) -> list[ValidationFinding]:
    if pressure_dimension_family(root) != "dynamic" or not has_perfect_gas_thermo(root):
        return []
    pressure = root / "0" / "p"
    if not pressure.is_file():
        return []
    text = read_text(pressure)
    findings: list[ValidationFinding] = []
    value = uniform_scalar_internal_field(text)
    if value is not None and value <= 0:
        findings.append(
            _nonpositive_absolute_pressure_finding(
                value=value,
                location="internalField",
                subject="0/p internalField",
            )
        )
    boundary = find_named_block(text, "boundaryField")
    if boundary:
        for patch in named_blocks(boundary.body):
            entries = primitive_entries(re.sub(r";\s*", ";\n", patch.body))
            if entries.get("type") != "fixedValue":
                continue
            boundary_value = _uniform_scalar_value(entries.get("value"))
            if boundary_value is None or boundary_value > 0:
                continue
            findings.append(
                _nonpositive_absolute_pressure_finding(
                    value=boundary_value,
                    location=f"boundaryField/{patch.name}/value",
                    subject=f"0/p fixedValue boundary '{patch.name}'",
                    patch=patch.name,
                )
            )
    return findings


def _positive_temperature_findings(root: Path) -> list[ValidationFinding]:
    if not has_perfect_gas_thermo(root):
        return []
    temperature = root / "0" / "T"
    if not temperature.is_file():
        return []
    text = read_text(temperature)
    findings: list[ValidationFinding] = []
    value = uniform_scalar_internal_field(text)
    if value is not None and value <= 0:
        findings.append(
            _nonpositive_temperature_finding(
                value=value,
                location="internalField",
                subject="0/T internalField",
            )
        )
    boundary = find_named_block(text, "boundaryField")
    if boundary:
        for patch in named_blocks(boundary.body):
            entries = _inline_aware_primitive_entries(patch.body)
            for key in ("value", "inletValue", "freestreamValue", "T0"):
                boundary_value = _uniform_scalar_value(entries.get(key))
                if boundary_value is None or boundary_value > 0:
                    continue
                findings.append(
                    _nonpositive_temperature_finding(
                        value=boundary_value,
                        location=f"boundaryField/{patch.name}/{key}",
                        subject=f"0/T boundary '{patch.name}' {key}",
                        patch=patch.name,
                        value_key=key,
                    )
                )
    return findings


def _uniform_scalar_value(raw: str | None) -> float | None:
    match = re.fullmatch(r"\s*uniform\s+([^\s]+)\s*", raw or "")
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _nonpositive_temperature_finding(
    *,
    value: float,
    location: str,
    subject: str,
    patch: str | None = None,
    value_key: str | None = None,
) -> ValidationFinding:
    evidence: dict[str, Any] = {
        "current_value": value,
        "required_condition": "uniform thermophysical temperature > 0 K",
        "recommended_tools": [
            "initialize_bounded_thermo_startup_fields",
            "patch_dictionary_entry",
        ],
        "recommended_tool": "initialize_bounded_thermo_startup_fields"
        if location == "internalField"
        else "patch_dictionary_entry",
        "do_not_guess_value": True,
        "static_confidence": "OpenFOAM_positive_perfect_gas_temperature_contract",
    }
    if patch:
        evidence["patch"] = patch
    if value_key:
        evidence["value_key"] = value_key
    return ValidationFinding(
        type="thermophysical_temperature_nonpositive",
        severity="fatal",
        file="0/T",
        location=location,
        message=(
            f"perfectGas thermophysical startup requires positive temperature; "
            f"{subject} is {value:g} K"
        ),
        evidence=evidence,
    )


def _nonpositive_absolute_pressure_finding(
    *, value: float, location: str, subject: str, patch: str | None = None
) -> ValidationFinding:
    evidence: dict[str, Any] = {
        "current_value": value,
        "required_condition": "uniform absolute pressure > 0",
        "recommended_tools": [
            "initialize_bounded_thermo_startup_fields",
            "patch_dictionary_entry",
        ],
        "recommended_tool": "initialize_bounded_thermo_startup_fields"
        if location == "internalField"
        else "patch_dictionary_entry",
        "do_not_guess_value": True,
    }
    if patch:
        evidence["patch"] = patch
    return ValidationFinding(
        type="absolute_pressure_nonpositive",
        severity="fatal",
        message=(
            f"perfect-gas thermophysical models require positive absolute pressure at {subject}; "
            f"found uniform {value:g}"
        ),
        file="0/p",
        location=location,
        evidence=evidence,
    )


def _internal_field_syntax_findings(rel: str, text: str) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(text)
    match = re.search(r"(?m)^\s*internalField\s+([^;\n]+)", cleaned)
    if not match:
        return []
    value = match.group(1).strip()
    if not value:
        return []
    first_token = value.split(None, 1)[0]
    if first_token in {"uniform", "nonuniform"}:
        return []
    if value.startswith("$") or value.startswith("#"):
        return []
    if not (re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", first_token) or value.startswith("(")):
        return []
    line_number = cleaned[: match.start()].count("\n") + 1
    return [
        ValidationFinding(
            type="invalid_internal_field_syntax",
            severity="fatal",
            file=rel,
            location=f"internalField at line {line_number}",
            message=(
                "initial field internalField must start with 'uniform' or 'nonuniform'; "
                "preserve the value and add the required keyword"
            ),
            evidence={
                "current_value": value[:160],
                "recommended_tool": "patch_dictionary_entry",
                "target_entry": "internalField",
            },
        )
    ]


def _brace_balance_findings(rel: str, text: str) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(text)
    depth = 0
    for line_number, line in enumerate(cleaned.splitlines(), start=1):
        for char in line:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth < 0:
                    return [
                        ValidationFinding(
                            type="dictionary_brace_mismatch",
                            severity="fatal",
                            file=rel,
                            location=f"line {line_number}",
                            message="OpenFOAM dictionary content has an unmatched closing brace",
                        )
                    ]
    if depth:
        return [
            ValidationFinding(
                type="dictionary_brace_mismatch",
                severity="fatal",
                file=rel,
                message=f"OpenFOAM dictionary content has {depth} unmatched opening brace(s)",
            )
        ]
    return []


def _anonymous_nested_block_findings(rel: str, text: str) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(text)
    previous_effective_line: tuple[int, str] | None = None
    findings: list[ValidationFinding] = []
    for line_number, line in enumerate(cleaned.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == "{" and previous_effective_line and previous_effective_line[1] == "{":
            findings.append(
                ValidationFinding(
                    type="dictionary_anonymous_nested_block",
                    severity="fatal",
                    file=rel,
                    location=f"line {line_number}",
                    message=(
                        "OpenFOAM dictionary content contains an anonymous nested block; "
                        "a nested dictionary block must have a keyword before '{'"
                    ),
                    evidence={"previous_open_brace_line": previous_effective_line[0]},
                )
            )
        previous_effective_line = (line_number, stripped)
    return findings


def _openfoam_parser_syntax_findings(rel: str, text: str) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(text)
    findings: list[ValidationFinding] = []
    findings.extend(_regex_key_syntax_findings(rel, cleaned))
    normalized_rel = Path(rel).as_posix()
    if normalized_rel == "system/fvSchemes":
        findings.extend(_fvschemes_top_level_scheme_entry_findings(rel, cleaned))
        findings.extend(_fvschemes_scheme_block_findings(rel, cleaned))
        findings.extend(_fvschemes_scheme_value_findings(rel, cleaned))
    if normalized_rel == "constant/transportProperties":
        findings.extend(_transport_properties_phase_list_findings(rel, cleaned))
    return findings


def _regex_key_syntax_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    normalized_rel = Path(rel).as_posix()
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^\([^)\n]*\|[^)\n]*\)[A-Za-z_][\w.\-]*\s*(?:\{|$)", stripped) or re.match(
            r"^\([^)\n]*\|[^)\n]*\)\s*(?:\{|$)", stripped
        ) or re.match(r"^[A-Za-z_][\w.\-]*\|[A-Za-z_][\w.\-]*\s*(?:\{|$)", stripped):
            findings.append(
                ValidationFinding(
                    type="dictionary_unquoted_regex_key",
                    severity="fatal",
                    file=rel,
                    location=f"line {line_number}",
                    message=(
                        "OpenFOAM dictionary key looks like an unquoted regex; quote the key or "
                        "patch the parent block with a valid OpenFOAM dictionary entry"
                    ),
                    evidence={"line": stripped[:240]},
                )
            )
            continue
        if (
            normalized_rel != "system/fvSolution"
            and not _looks_like_initial_field(rel, text)
            and re.match(r'^"\([^"\n]*\|[^"\n]*\)"\s*\{', stripped)
        ):
            findings.append(
                ValidationFinding(
                    type="dictionary_regex_key_outside_fvsolution_risk",
                    severity="fatal",
                    file=rel,
                    location=f"line {line_number}",
                    message=(
                        "regex-like dictionary keys are only safe in narrow fvSolution solver contexts; "
                        "use the concrete OpenFOAM coefficient block name for this file"
                    ),
                    evidence={"line": stripped[:240]},
                )
            )
    return findings


def _fvschemes_top_level_scheme_entry_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    depth = 0
    scheme_entry = re.compile(
        r'^\s*("[^"\n]*\([^"\n]*\)[^"\n]*"|[A-Za-z_][\w]*\([^;{}\n]*\)|[A-Za-z_][\w]*\(\([^;{}\n]*\)\))\s+[^;{}\n]+;'
    )
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if depth == 0 and scheme_entry.match(stripped):
            findings.append(
                ValidationFinding(
                    type="fvschemes_scheme_entry_outside_scheme_dict",
                    severity="fatal",
                    file=rel,
                    location=f"line {line_number}",
                    message=(
                        "fvSchemes scheme entry is at top level; patch it inside the matching "
                        "scheme dictionary such as divSchemes, gradSchemes, or laplacianSchemes"
                    ),
                    evidence={
                        "recommended_tool": "patch_dictionary_entry",
                        "line": stripped[:240],
                    },
                )
            )
        depth += line.count("{")
        depth -= line.count("}")
        if depth < 0:
            depth = 0
    return findings


def _fvschemes_scheme_block_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    scheme_dicts = {
        "ddtSchemes",
        "gradSchemes",
        "divSchemes",
        "laplacianSchemes",
        "interpolationSchemes",
        "snGradSchemes",
        "fluxRequired",
        "wallDist",
    }
    for name in scheme_dicts:
        block = find_named_block(text, name)
        if not block:
            continue
        for child in named_blocks(block.body):
            findings.append(
                ValidationFinding(
                    type="fvschemes_scheme_entry_written_as_block",
                    severity="fatal",
                    file=rel,
                    location=f"{name}/{child.name}",
                    message=(
                        f"fvSchemes entry {name}/{child.name} was written as a dictionary block; "
                        "OpenFOAM expects a primitive scheme entry ending with ';'"
                    ),
                    evidence={
                        "recommended_tool": "patch_dictionary_entry",
                        "entry_path": f"{name}/{child.name}",
                        "block_body": child.body.strip()[:500],
                    },
                )
            )
        for match in re.finditer(r'(?m)^\s*("[^"\n]+"|[^\s;{}\n]*\([^;{}\n]*\)[^\s;{}\n]*)\s*\{', block.body):
            entry_name = match.group(1).strip('"')
            findings.append(
                ValidationFinding(
                    type="fvschemes_scheme_entry_written_as_block",
                    severity="fatal",
                    file=rel,
                    location=f"{name}/{entry_name}",
                    message=(
                        f"fvSchemes entry {name}/{entry_name} was written as a dictionary block; "
                        "OpenFOAM expects a primitive scheme entry ending with ';'"
                    ),
                    evidence={
                        "recommended_tool": "patch_dictionary_entry",
                        "entry_path": f"{name}/{entry_name}",
                    },
                )
            )
    return findings


def _fvschemes_scheme_value_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for block_name in {
        "gradSchemes",
        "divSchemes",
        "laplacianSchemes",
        "interpolationSchemes",
        "snGradSchemes",
    }:
        block = find_named_block(text, block_name)
        if not block:
            continue
        for entry_name, value in primitive_entries(block.body).items():
            if re.match(r'^"[^"\n;]*"$', value.strip()):
                findings.append(
                    ValidationFinding(
                        type="fvschemes_scheme_value_quoted_string",
                        severity="fatal",
                        file=rel,
                        location=f"{block_name}/{entry_name}",
                        message=(
                            "fvSchemes scheme value is written as one quoted string; "
                            "OpenFOAM expects unquoted scheme tokens such as Gauss LUST grad(U)"
                        ),
                        evidence={
                            "recommended_tool": "patch_dictionary_entry",
                            "entry_path": f"{block_name}/{entry_name}",
                            "value": value,
                        },
                    )
                )
            if re.search(r"\bGauss\s+LUST\b(?![^\n;]*\bgrad\s*\()", value):
                findings.append(
                    ValidationFinding(
                        type="fvschemes_lust_missing_grad_argument",
                        severity="fatal",
                        file=rel,
                        location=f"{block_name}/{entry_name}",
                        message=(
                            "fvSchemes uses Gauss LUST without the required grad(...) argument; "
                            "OpenFOAM can fail with read beyond EOF while parsing this scheme"
                        ),
                        evidence={
                            "recommended_tool": "patch_dictionary_entry",
                            "entry_path": f"{block_name}/{entry_name}",
                            "value": value,
                        },
                    )
                )
            if re.search(r"\bLUST\b", value) and not re.search(r"\bGauss\s+LUST\b", value):
                findings.append(
                    ValidationFinding(
                        type="fvschemes_lust_missing_gauss_convection",
                        severity="fatal",
                        file=rel,
                        location=f"{block_name}/{entry_name}",
                        message=(
                            "fvSchemes uses LUST without the Gauss convection type; "
                            "OpenFOAM reports Unknown convection type LUST for this form"
                        ),
                        evidence={
                            "recommended_tool": "patch_dictionary_entry",
                            "entry_path": f"{block_name}/{entry_name}",
                            "value": value,
                        },
                    )
                )
    return findings


def _transport_properties_phase_list_findings(rel: str, text: str) -> list[ValidationFinding]:
    match = re.search(r"(?ms)^\s*phases\s*\((.*?)\)\s*;", text)
    if not match:
        return []
    body = match.group(1)
    if "{" not in body and "}" not in body:
        return []
    return [
        ValidationFinding(
            type="transport_properties_phase_list_contains_blocks",
            severity="warn",
            file=rel,
            location="phases",
            message=(
                "constant/transportProperties phases contains per-phase dictionaries; this is valid "
                "for OpenFOAM multiphaseInterFoam-style cases but may be wrong for interFoam-style "
                "phase-name-list cases"
            ),
            evidence={
                "phase_list_preview": body.strip()[:500],
            },
        )
    ]


def _dictionary_macro_alias_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for match in re.finditer(r'\$"([^"]+)"\s*;', strip_foam_comments(text)):
        macro_name = match.group(1)
        findings.append(
            ValidationFinding(
                type="dictionary_quoted_macro_reference",
                severity="fatal",
                file=rel,
                location=macro_name,
                message=(
                    f"dictionary uses quoted macro reference $\"{macro_name}\"; "
                    "OpenFOAM macro references must use unquoted variable names and regex keys must be expanded explicitly"
                ),
                evidence={
                    "macro_name": macro_name,
                    "recommended_tool": "patch_dictionary_block",
                },
            )
        )
    for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.\-]*)\s*\{\s*\$([A-Za-z_][\w.\-]*)\s*\}", text):
        target_block = match.group(1)
        source_block = match.group(2)
        source = find_named_block(text, source_block)
        if not source:
            continue
        if not _block_body_has_quoted_regex_key(source.body):
            continue
        recommended_tool = (
            "normalize_fvsolution_relaxation_factors_alias"
            if rel == "system/fvSolution"
            and target_block == "relaxationFactors"
            and source_block.startswith("relaxationFactors-")
            else "patch_dictionary_block"
        )
        findings.append(
            ValidationFinding(
                type="dictionary_macro_block_alias_regex_risk",
                severity="fatal",
                file=rel,
                location=target_block,
                message=(
                    f"dictionary block {target_block} aliases ${source_block}; quoted regex entries in "
                    "the source block can be expanded by OpenFOAM as invalid file-name path segments"
                ),
                evidence={
                    "target_block": target_block,
                    "source_block": source_block,
                    "source_body": source.body.strip(),
                    "recommended_tool": recommended_tool,
                },
            )
        )
    return findings


def _block_body_has_quoted_regex_key(body: str) -> bool:
    return re.search(r'(?m)^\s*"\.\*[^"]*"\s+(?:[^;{}]+;|\{)', strip_foam_comments(body)) is not None


def _looks_like_initial_field(rel: str, text: str) -> bool:
    if _is_field_include_fragment(rel):
        return False
    if rel.startswith("0/"):
        return True
    foam_file = find_named_block(text, "FoamFile")
    foam_class = primitive_entry(foam_file.body, "class") if foam_file else None
    return bool(foam_class and foam_class.endswith("Field"))


def _is_field_include_fragment(rel: str) -> bool:
    normalized = rel.replace("\\", "/").strip("/")
    return normalized == "0/include" or normalized.startswith("0/include/")


def _patch_value_entry_findings(rel: str, text: str) -> list[ValidationFinding]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        patch_type = entries.get("type")
        if not patch_type or not _patch_type_requires_value_entry(patch_type):
            continue
        if "value" in entries:
            continue
        findings.append(
            ValidationFinding(
                type="boundary_patch_value_missing",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{block.name}",
                message=f"field patch {block.name} uses type {patch_type} but does not define value",
                evidence={
                    "patch": block.name,
                    "patch_type": patch_type,
                    "recommended_tool": "normalize_boundary_patch_required_values",
                },
            )
        )
    return findings


def _patch_type_requires_value_entry(patch_type: str) -> bool:
    if patch_type in {"calculated", "fixedValue"}:
        return True
    return patch_type.endswith("WallFunction")


BOUNDARY_CONDITION_REQUIRED_ENTRIES: dict[str, tuple[str, ...]] = {
    "alphaContactAngle": ("limit",),
    "constantAlphaContactAngle": ("limit",),
    "dynamicAlphaContactAngle": ("limit",),
    "freestreamPressure": ("freestreamValue",),
    "freestreamVelocity": ("freestreamValue",),
    "inletOutlet": ("inletValue", "value"),
    "pressureInletOutletVelocity": ("value",),
    "totalPressure": ("p0", "value"),
    "totalTemperature": ("T0", "value"),
}

BOUNDARY_CONDITION_REQUIRED_BLOCKS: dict[str, tuple[str, ...]] = {
    "freestream": ("freestreamBC",),
}


VALID_FREESTREAM_PATCH_TYPES = {
    "freestream",
    "freestreamPressure",
    "freestreamVelocity",
}


def _boundary_condition_semantics_findings(rel: str, text: str) -> list[ValidationFinding]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    foam_class = _foam_file_class(text)
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        patch_type = entries.get("type")
        if not patch_type:
            shorthand = _boundary_patch_type_shorthand(block.body)
            if shorthand:
                findings.append(
                    ValidationFinding(
                        type="boundary_patch_type_shorthand",
                        severity="fatal",
                        file=rel,
                        location=f"boundaryField/{block.name}",
                        message=(
                            f"field patch {block.name} contains bare patchField type {shorthand}; "
                            "OpenFOAM requires an explicit 'type <patchField>;' entry"
                        ),
                        evidence={
                            "patch": block.name,
                            "patch_type": shorthand,
                            "recommended_tool": "normalize_boundary_patch_type_shorthand",
                        },
                    )
                )
            continue
        if patch_type.startswith("freestream") and patch_type not in VALID_FREESTREAM_PATCH_TYPES:
            findings.append(
                ValidationFinding(
                    type="invalid_freestream_patch_type",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses unsupported freestream-derived patchField "
                        f"type {patch_type}; use freestream with a freestreamBC sub-block when same-field "
                        "value evidence is available"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "replacement_patch_type": "freestream",
                        "valid_freestream_patch_types": sorted(VALID_FREESTREAM_PATCH_TYPES),
                        "recommended_tool": "normalize_invalid_freestream_patch_types",
                    },
                )
            )
            continue
        if _freestream_patch_type_incompatible_with_field_class(patch_type, foam_class):
            findings.append(
                ValidationFinding(
                    type="invalid_freestream_patch_type",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses {patch_type}, which is incompatible with "
                        f"{foam_class or 'this field class'}; use generic freestream with same-field value evidence"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "field_class": foam_class,
                        "replacement_patch_type": "freestream",
                        "recommended_tool": "normalize_invalid_freestream_patch_types",
                        "static_confidence": "OpenFOAM_field_specific_patchField_contract",
                    },
                )
            )
            continue
        alias_replacement = _unregistered_patch_type_alias_replacement(patch_type)
        if alias_replacement:
            findings.append(
                ValidationFinding(
                    type="boundary_patch_type_alias",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses unregistered patchField alias {patch_type}; "
                        f"use registered patchField type {alias_replacement}"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "replacement_patch_type": alias_replacement,
                        "recommended_tool": "normalize_nonwall_wall_function_patch_types",
                        "static_confidence": "OpenFOAM_registered_patchField_contract",
                    },
                )
            )
            continue
        if (
            patch_type == "uniformFixedValue"
            and "uniformValue" not in entries
            and find_named_block(block.body, "uniformValue") is None
        ):
            findings.append(
                ValidationFinding(
                    type="boundary_condition_required_entry_missing",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses uniformFixedValue but is missing required entry: uniformValue"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "missing_entries": ["uniformValue"],
                        "recommended_tool": "normalize_boundary_patch_required_values",
                    },
                )
            )
        missing_entries = [
            entry
            for entry in BOUNDARY_CONDITION_REQUIRED_ENTRIES.get(patch_type, ())
            if entry not in entries
        ]
        if missing_entries:
            recommended_tool = (
                "normalize_alpha_contact_angle_boundary"
                if patch_type in {"alphaContactAngle", "constantAlphaContactAngle", "dynamicAlphaContactAngle"}
                else "normalize_boundary_patch_required_values"
            )
            findings.append(
                ValidationFinding(
                    type="boundary_condition_required_entry_missing",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses {patch_type} but is missing required "
                        f"entr{'y' if len(missing_entries) == 1 else 'ies'}: {', '.join(missing_entries)}"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "missing_entries": missing_entries,
                        "recommended_tool": recommended_tool,
                    },
                )
            )
        missing_blocks = [
            child
            for child in BOUNDARY_CONDITION_REQUIRED_BLOCKS.get(patch_type, ())
            if find_named_block(block.body, child) is None
        ]
        if patch_type == "freestream" and "freestreamValue" in entries:
            missing_blocks = []
        if missing_blocks:
            recommended_tool = (
                "normalize_freestream_boundary_condition"
                if patch_type == "freestream" and missing_blocks == ["freestreamBC"]
                else "patch_boundary_field"
            )
            findings.append(
                ValidationFinding(
                    type="boundary_condition_required_block_missing",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"field patch {block.name} uses {patch_type} but is missing required "
                        f"sub-block{'s' if len(missing_blocks) > 1 else ''}: {', '.join(missing_blocks)}"
                    ),
                    evidence={
                        "patch": block.name,
                        "patch_type": patch_type,
                        "missing_blocks": missing_blocks,
                        "recommended_tool": recommended_tool,
                    },
                )
            )
    return findings


def _boundary_patch_type_shorthand(body: str) -> str | None:
    match = re.search(r"(?m)^\s*([A-Za-z_][\w:.-]*)\s*;\s*", body)
    if not match:
        return None
    value = match.group(1)
    if (
        value in {
            "calculated",
            "empty",
            "fixedValue",
            "freestream",
            "freestreamPressure",
            "freestreamVelocity",
            "inletOutlet",
            "noSlip",
            "pressureInletOutletVelocity",
            "slip",
            "symmetry",
            "symmetryPlane",
            "totalPressure",
            "totalTemperature",
            "wedge",
            "waveTransmissive",
            "zeroGradient",
        }
        or value.endswith("WallFunction")
        or "::" in value
    ):
        return value
    return None


def _foam_file_class(text: str) -> str | None:
    foam_file = find_named_block(text, "FoamFile")
    return primitive_entry(foam_file.body, "class") if foam_file else None


def _freestream_patch_type_incompatible_with_field_class(patch_type: str | None, foam_class: str | None) -> bool:
    if not patch_type or not foam_class:
        return False
    if patch_type == "freestreamVelocity":
        return foam_class != "volVectorField"
    if patch_type == "freestreamPressure":
        return foam_class != "volScalarField"
    return False


def _unregistered_patch_type_alias_replacement(patch_type: str | None) -> str | None:
    aliases = {
        "nutWallFunction": "nutUWallFunction",
        "nuTildaWallFunction": "fixedValue",
        "nutSpalartAllmarasWallFunction": "nutUWallFunction",
        "compressible::nutkWallFunction": "nutkWallFunction",
        "compressible::kqRWallFunction": "kqRWallFunction",
        "compressible::epsilonWallFunction": "epsilonWallFunction",
    }
    return aliases.get(str(patch_type or ""))


COMPRESSIBLE_BC_TYPES_REQUIRING_GAMMA = {
    "totalPressure",
    "totalTemperature",
    "waveTransmissive",
}


def _compressible_boundary_condition_gamma_findings(root: Path, rel: str, text: str) -> list[ValidationFinding]:
    if not _case_has_thermophysical_model(root):
        return []
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        patch_type = entries.get("type")
        if patch_type not in COMPRESSIBLE_BC_TYPES_REQUIRING_GAMMA or "gamma" in entries:
            continue
        findings.append(
            ValidationFinding(
                type="compressible_boundary_condition_gamma_missing",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{block.name}",
                message=(
                    f"thermophysical field patch {block.name} uses {patch_type} but is missing required entry: gamma"
                ),
                evidence={
                    "patch": block.name,
                    "patch_type": patch_type,
                    "missing_entries": ["gamma"],
                    "recommended_tool": "normalize_boundary_patch_required_values",
                    "static_confidence": "OpenFOAM_compressible_patchField_required_entry",
                },
            )
        )
    return findings


def _compressible_boundary_condition_psi_findings(root: Path, rel: str, text: str) -> list[ValidationFinding]:
    if not _case_has_thermophysical_model(root) or Path(rel).name != "p":
        return []
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        patch_type = entries.get("type")
        if patch_type not in {"waveTransmissive", "totalPressure"}:
            continue
        if entries.get("psi") != "psi":
            continue
        findings.append(
            ValidationFinding(
                type="compressible_boundary_condition_psi_unregistered",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{block.name}/psi",
                message=(
                    f"thermophysical pressure patch {block.name} uses psi psi; "
                    "OpenFOAM thermophysical cases commonly register this object as thermo:psi"
                ),
                evidence={
                    "patch": block.name,
                    "patch_type": patch_type,
                    "current": "psi",
                    "suggested": "thermo:psi",
                    "recommended_tool": "normalize_thermo_psi_boundary_fields",
                    "static_confidence": "OpenFOAM_thermophysical_object_registry_contract",
                },
            )
        )
    return findings


def _inline_aware_primitive_entries(text: str) -> dict[str, str]:
    normalized = _collapse_top_level_nonuniform_list_entries(text)
    return primitive_entries(re.sub(r";\s*", ";\n", normalized))


def _collapse_top_level_nonuniform_list_entries(text: str) -> str:
    cleaned = strip_foam_comments(text)
    lines = cleaned.splitlines()
    output: list[str] = []
    index = 0
    pattern = re.compile(r"^(\s*([A-Za-z_][\w.\-]*)\s+nonuniform\s+List<[^>]+>)\s*$")
    while index < len(lines):
        line = lines[index]
        match = pattern.match(line)
        if not match:
            output.append(line)
            index += 1
            continue
        depth = 0
        end = index
        saw_list = False
        while end + 1 < len(lines):
            end += 1
            stripped = lines[end].strip()
            if stripped == "(":
                depth += 1
                saw_list = True
            elif stripped == ")":
                depth = max(0, depth - 1)
            elif stripped == ";" and saw_list and depth == 0:
                break
        if saw_list and end < len(lines) and lines[end].strip() == ";":
            output.append(f"{match.group(1)} <nonuniform-list>;")
            index = end + 1
        else:
            output.append(line)
            index += 1
    return "\n".join(output)


THERMOTYPE_REQUIRED_ENTRIES = (
    "type",
    "mixture",
    "transport",
    "thermo",
    "equationOfState",
    "specie",
    "energy",
)


def _dictionary_sanity_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for path in _candidate_dictionary_files(root):
        rel = path.relative_to(root).as_posix()
        text = read_text(path)
        if any(char in text for char in ("\u00a0", "\u2007", "\u202f", "\u3000", "\u807d")):
            findings.append(
                ValidationFinding(
                    type="dictionary_text_encoding_risk",
                    severity="fatal",
                    file=rel,
                    message=f"OpenFOAM dictionary contains non-ASCII spacing or mojibake characters: {rel}",
                )
            )
        for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.\-]*(?:/[A-Za-z_][\w.\-]*)+)\s*\{", text):
            findings.append(
                ValidationFinding(
                    type="dictionary_block_path_literal",
                    severity="fatal",
                    file=rel,
                    location=match.group(1),
                    message=(
                        "dictionary contains a literal slash-delimited block name; "
                        "use nested dictionary blocks instead"
                    ),
                )
            )
        findings.extend(_dictionary_macro_alias_findings(rel, text))
        findings.extend(_duplicate_control_dict_primitive_findings(rel, text))
        findings.extend(_control_dict_word_enum_findings(rel, text))
        for block in named_blocks(text):
            nested_same = find_named_block(block.body, block.name)
            if nested_same:
                findings.append(
                    ValidationFinding(
                        type="dictionary_redundant_nested_block",
                        severity="fatal",
                        file=rel,
                        location=block.name,
                        message=f"dictionary block {block.name} contains a redundant nested {block.name} block",
                    )
                )
        findings.extend(_line_continuation_artifact_findings(rel, text))
        findings.extend(_anonymous_nested_block_findings(rel, text))
        findings.extend(_openfoam_parser_syntax_findings(rel, text))
        findings.extend(_invalid_approximate_numeric_literal_findings(rel, text))
        findings.extend(_thermophysical_properties_findings(root, rel, text))
        findings.extend(_reacting_chemistry_file_findings(root, rel, text))
    return findings


CONTROL_DICT_DUPLICATE_PRIMITIVE_KEYS = {
    "application",
    "startFrom",
    "startTime",
    "stopAt",
    "endTime",
    "deltaT",
    "writeControl",
    "writeInterval",
    "purgeWrite",
    "adjustTimeStep",
    "maxCo",
    "maxDeltaT",
}

CONTROL_DICT_WORD_ENUM_VALUES = {
    "startFrom": {"startTime", "firstTime", "latestTime"},
    "stopAt": {"endTime", "writeNow", "noWriteNow", "nextWrite"},
    "writeControl": {"timeStep", "runTime", "adjustableRunTime", "cpuTime", "clockTime"},
}


def _duplicate_control_dict_primitive_findings(rel: str, text: str) -> list[ValidationFinding]:
    if rel != "system/controlDict":
        return []
    occurrences = _top_level_primitive_occurrences(text)
    findings: list[ValidationFinding] = []
    for key in sorted(CONTROL_DICT_DUPLICATE_PRIMITIVE_KEYS):
        items = occurrences.get(key, [])
        if len(items) < 2:
            continue
        values = [str(item["value"]) for item in items]
        severity = "fatal" if len(set(values)) > 1 else "warn"
        if severity == "fatal":
            message = (
                f"system/controlDict repeats top-level entry {key} with different values; "
                "later entries can silently shadow earlier repairs"
            )
        else:
            message = f"system/controlDict repeats top-level entry {key}; remove duplicates before further patching"
        findings.append(
            ValidationFinding(
                type="control_dict_duplicate_top_level_entry",
                severity=severity,
                file=rel,
                location=key,
                message=message,
                evidence={
                    "key": key,
                    "occurrences": items,
                    "effective_value": values[-1],
                    "recommended_tool": "normalize_control_dict_duplicate_entries",
                    "static_confidence": "dictionary_shadowing_contract",
                },
            )
        )
    return findings


def _control_dict_word_enum_findings(rel: str, text: str) -> list[ValidationFinding]:
    if rel != "system/controlDict":
        return []
    occurrences = _top_level_primitive_occurrences(text)
    findings: list[ValidationFinding] = []
    for key, allowed_values in sorted(CONTROL_DICT_WORD_ENUM_VALUES.items()):
        items = occurrences.get(key, [])
        if not items:
            continue
        effective = str(items[-1]["value"])
        if effective.startswith("$") or effective in allowed_values:
            continue
        suggested_value = _suggest_control_dict_word_enum_value(key, effective, occurrences)
        findings.append(
            ValidationFinding(
                type="control_dict_invalid_word_enum_value",
                severity="fatal",
                file=rel,
                location=key,
                message=(
                    f"system/controlDict entry {key} expects one of "
                    f"{', '.join(sorted(allowed_values))}, not {effective!r}"
                ),
                evidence={
                    "key": key,
                    "value": effective,
                    "line": items[-1]["line"],
                    "allowed_values": sorted(allowed_values),
                    "recommended_tool": "patch_dictionary_entry",
                    "recommended_patch": {
                        "relative_path": "system/controlDict",
                        "key": key,
                        "value": suggested_value,
                    },
                    "static_confidence": "OpenFOAM_controlDict_word_enum_contract",
                },
            )
        )
    return findings


def _suggest_control_dict_word_enum_value(
    key: str,
    value: str,
    occurrences: dict[str, list[dict[str, object]]],
) -> str:
    if key == "writeControl":
        write_interval = str((occurrences.get("writeInterval") or [{"value": ""}])[-1]["value"])
        if _looks_numeric_token(value) and _looks_numeric_token(write_interval):
            return "runTime"
        return "timeStep"
    if key == "startFrom":
        return "startTime"
    if key == "stopAt":
        return "endTime"
    return sorted(CONTROL_DICT_WORD_ENUM_VALUES[key])[0]


def _looks_numeric_token(value: str) -> bool:
    return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value.strip()))


def _top_level_primitive_occurrences(text: str) -> dict[str, list[dict[str, object]]]:
    entries: dict[str, list[dict[str, object]]] = {}
    depth = 0
    key_pattern = r'(?:"[^"\n]+"|[A-Za-z_][\w.\-]*)'
    entry_pattern = re.compile(rf"^\s*({key_pattern})\s+([^;{{}}\n]+);\s*$")
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped_for_depth = _strip_foam_line_comments(line)
        if depth == 0:
            match = entry_pattern.match(stripped_for_depth)
            if match:
                key = match.group(1).strip('"')
                value = match.group(2).strip()
                entries.setdefault(key, []).append({"line": line_number, "value": value})
        depth += stripped_for_depth.count("{")
        depth -= stripped_for_depth.count("}")
        if depth < 0:
            depth = 0
    return entries


def _strip_foam_line_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"//.*", "", text)


def _invalid_approximate_numeric_literal_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    cleaned = strip_foam_comments(text)
    for line_number, line in enumerate(cleaned.splitlines(), start=1):
        match = re.search(r"(?<![A-Za-z0-9_.])~\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", line)
        if not match:
            continue
        findings.append(
            ValidationFinding(
                type="openfoam_invalid_approximate_numeric_literal",
                severity="fatal",
                file=rel,
                location=f"line {line_number}",
                message=(
                    f"{rel} contains approximate numeric literal {match.group(0)!r}; "
                    "OpenFOAM scalar/list entries must use exact numeric tokens"
                ),
                evidence={
                    "line": line_number,
                    "token": match.group(0),
                    "recommended_tool": "patch_dictionary_entry",
                    "static_confidence": "openfoam_token_contract",
                },
            )
        )
    return findings


def _dynamic_mesh_legality_findings(root: Path) -> list[ValidationFinding]:
    path = root / "constant" / "dynamicMeshDict"
    if not path.is_file():
        return []
    rel = path.relative_to(root).as_posix()
    text = read_text(path)
    findings: list[ValidationFinding] = []
    dynamic_fv_mesh = primitive_entry(text, "dynamicFvMesh")
    if dynamic_fv_mesh == "solidBodyMotionFvMesh":
        findings.append(
            ValidationFinding(
                type="dynamic_mesh_legacy_solid_body_motion_type",
                severity="fatal",
                file=rel,
                location="dynamicFvMesh",
                message=(
                    "dynamicMeshDict uses legacy/unavailable solidBodyMotionFvMesh; "
                    "OpenFOAM 2406 expects dynamicMotionSolverFvMesh with motionSolver solidBody"
                ),
                evidence={
                    "current_value": dynamic_fv_mesh,
                    "recommended_value": "dynamicMotionSolverFvMesh",
                    "recommended_tool": "patch_dictionary_entry",
                },
            )
        )
    if dynamic_fv_mesh == "staticFvMesh" and (
        primitive_entry(text, "solidBodyMotionFunction")
        or primitive_entry(text, "motionSolver")
        or primitive_entry(text, "amplitude")
        or primitive_entry(text, "omega")
    ):
        findings.append(
            ValidationFinding(
                type="dynamic_mesh_motion_disabled_by_static_mesh",
                severity="fatal",
                file=rel,
                location="dynamicFvMesh",
                message=(
                    "dynamicMeshDict contains motion entries but dynamicFvMesh is staticFvMesh; "
                    "do not disable mesh motion to bypass a dynamic-mesh error"
                ),
                evidence={
                    "current_value": dynamic_fv_mesh,
                    "recommended_tool": "patch_dictionary_entry",
                },
            )
        )
    cell_zone = primitive_entry(text, "cellZone")
    if cell_zone:
        zones = _cell_zone_names(root)
        if zones and cell_zone not in zones:
            findings.append(
                ValidationFinding(
                    type="dynamic_mesh_cell_zone_missing",
                    severity="fatal",
                    file=rel,
                    location="cellZone",
                    message=(
                        f"dynamicMeshDict references cellZone {cell_zone}, but that zone is not present "
                        "in constant/polyMesh/cellZones"
                    ),
                    evidence={
                        "cellZone": cell_zone,
                        "available_cellZones": sorted(zones),
                        "recommended_tool": "patch_dictionary_entry",
                    },
                )
            )
    coeffs = find_named_block(text, "velocityLaplacianCoeffs")
    if coeffs is None:
        return findings
    if find_named_block(coeffs.body, "diffusivity") is not None:
        findings.append(
            ValidationFinding(
                type="dynamic_mesh_diffusivity_expected_primitive",
                severity="fatal",
                file=rel,
                location="velocityLaplacianCoeffs/diffusivity",
                message=(
                    "velocityLaplacianCoeffs/diffusivity is a dictionary block; "
                    "OpenFOAM velocityLaplacian motion solvers expect a primitive diffusivity entry"
                ),
                evidence={"recommended_tool": "patch_dictionary_entry"},
            )
        )
    elif primitive_entry(coeffs.body, "diffusivity") is None:
        findings.append(
            ValidationFinding(
                type="dynamic_mesh_diffusivity_missing",
                severity="fatal",
                file=rel,
                location="velocityLaplacianCoeffs/diffusivity",
                message="velocityLaplacianCoeffs is missing a diffusivity primitive entry",
                evidence={"recommended_tool": "patch_dictionary_entry"},
            )
        )
    return findings


def _phase_mean_velocity_legality_findings(root: Path) -> list[ValidationFinding]:
    velocity_path = root / "0" / "U"
    if not velocity_path.is_file():
        return []
    text = expand_field_local_includes(velocity_path, read_text(velocity_path))
    boundary_block = find_named_block(text, "boundaryField")
    boundary = parse_boundary_field(text)
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    raw_patch_bodies = {block.name: block.body for block in named_blocks(boundary_block.body)} if boundary_block else {}
    for patch_name, parsed_entries in boundary.items():
        entries = {
            **parsed_entries,
            **primitive_entries(raw_patch_bodies.get(patch_name, "")),
        }
        if entries.get("type") != "outletPhaseMeanVelocity":
            continue
        alpha_name = entries.get("alpha")
        if not alpha_name:
            findings.append(
                ValidationFinding(
                    type="phase_mean_velocity_alpha_missing",
                    severity="fatal",
                    file="0/U",
                    location=f"boundaryField/{patch_name}",
                    message="outletPhaseMeanVelocity requires an alpha entry naming the phase-fraction field",
                    evidence={"patch": patch_name},
                )
            )
            continue
        alpha_path = root / "0" / alpha_name
        if alpha_path.is_file() and _field_appears_uniform_zero(alpha_path):
            findings.append(
                ValidationFinding(
                    type="phase_mean_velocity_zero_alpha_risk",
                    severity="fatal",
                    file="0/U",
                    location=f"boundaryField/{patch_name}",
                    message=(
                        "outletPhaseMeanVelocity is unsafe when the referenced phase-fraction field "
                        f"{alpha_name} appears uniformly zero; this can trigger division by zero"
                    ),
                    evidence={"patch": patch_name, "alpha": alpha_name},
                )
            )
    return findings


def _field_appears_uniform_zero(path: Path) -> bool:
    text = strip_foam_comments(read_text(path)).lower()
    if not re.search(r"\binternalfield\s+uniform\s+0\s*;", text):
        return False
    boundary = parse_boundary_field(text)
    if not boundary:
        return True
    boundary_block = find_named_block(text, "boundaryField")
    raw_patch_bodies = {block.name: block.body for block in named_blocks(boundary_block.body)} if boundary_block else {}
    values = [
        primitive_entries(raw_patch_bodies.get(patch_name, "")).get("value", "").strip().lower()
        for patch_name in boundary
    ]
    return all(value in {"", "uniform 0", "$internalfield"} for value in values)


def _line_continuation_artifact_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.rstrip()
        if not stripped.endswith("\\"):
            continue
        before_slash = stripped[:-1].rstrip()
        if not before_slash or _is_decorative_backslash_line(before_slash):
            continue
        findings.append(
            ValidationFinding(
                type="dictionary_line_continuation_artifact",
                severity="fatal",
                file=rel,
                location=f"line {line_number}",
                message=(
                    "OpenFOAM dictionary content contains a suspicious trailing backslash; "
                    "this usually means escaped multi-line text was written literally"
                ),
                evidence={
                    "line": before_slash[-120:],
                    "recommended_tool": "write_openfoam_file",
                },
            )
        )
        if len(findings) >= 5:
            break
    return findings


def _json_syntax_artifact_findings(rel: str, text: str) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    cleaned = strip_foam_comments(text)
    for line_number, line in enumerate(cleaned.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if re.search(r'(^|[\{,]\s*)"[A-Za-z_][\w.\-]*"\s*:', stripped):
            findings.append(
                ValidationFinding(
                    type="dictionary_json_syntax_artifact",
                    severity="fatal",
                    file=rel,
                    location=f"line {line_number}",
                    message=(
                        "OpenFOAM dictionary content uses JSON-style quoted keys with ':'; "
                        "write entries as 'key value;' instead"
                    ),
                    evidence={
                        "line": stripped[:240],
                        "recommended_tool": "patch_dictionary_entry",
                    },
                )
            )
            if len(findings) >= 5:
                break
    return findings


def _is_decorative_backslash_line(text: str) -> bool:
    stripped = text.strip()
    if stripped.startswith(("/*", "*", "|", "\\*", "//")):
        return True
    return stripped.endswith("|")


def _thermophysical_properties_findings(root: Path, rel: str, text: str) -> list[ValidationFinding]:
    if Path(rel).as_posix() != "constant/thermophysicalProperties":
        return []
    if _is_multiphase_compressible_interfoam_thermo(root, text):
        return []
    blocks = [block for block in named_blocks(text) if block.name == "thermoType"]
    findings: list[ValidationFinding] = []
    if not blocks:
        return [
            ValidationFinding(
                type="thermophysical_thermotype_missing",
                severity="fatal",
                file=rel,
                location="thermoType",
                message="thermophysicalProperties is missing the required thermoType block",
                evidence={
                    "required_block": "thermoType",
                    "recommended_tool": "patch_dictionary_block",
                },
            )
        ]
    if len(blocks) > 1:
        suggested_content = _thermophysical_without_duplicate_thermotype(text)
        findings.append(
            ValidationFinding(
                type="thermophysical_thermotype_duplicate",
                severity="fatal",
                file=rel,
                location="thermoType",
                message=(
                    "thermophysicalProperties contains multiple thermoType blocks; replace them with one complete "
                    "thermoType block instead of deleting an arbitrary duplicate"
                ),
                evidence={
                    "block_count": len(blocks),
                    "required_entries": list(THERMOTYPE_REQUIRED_ENTRIES),
                    "recommended_tool": "patch_dictionary_block",
                    "suggested_content": suggested_content,
                },
            )
        )
    for index, block in enumerate(blocks, start=1):
        entries = primitive_entries(block.body)
        missing = [entry for entry in THERMOTYPE_REQUIRED_ENTRIES if entry not in entries]
        if not missing:
            if entries.get("transport") == "sutherland":
                findings.extend(_sutherland_transport_findings(rel, text))
            if entries.get("transport") == "const":
                findings.extend(_const_transport_viscosity_findings(root, rel, text))
            continue
        findings.append(
            ValidationFinding(
                type="thermophysical_thermotype_entry_missing",
                severity="fatal",
                file=rel,
                location="thermoType" if len(blocks) == 1 else f"thermoType[{index}]",
                message=f"thermoType is missing required entr{'y' if len(missing) == 1 else 'ies'}: {', '.join(missing)}",
                evidence={
                    "missing_entries": missing,
                    "required_entries": list(THERMOTYPE_REQUIRED_ENTRIES),
                    "recommended_tool": "patch_dictionary_block",
                },
            )
        )
    return findings


def _const_transport_viscosity_findings(root: Path, rel: str, text: str) -> list[ValidationFinding]:
    mixture = find_named_block(text, "mixture")
    transport = find_named_block(mixture.body, "transport") if mixture else None
    entries = primitive_entries(transport.body) if transport else {}
    mu = _scalar_literal(entries.get("mu"))
    if mu is None or mu > 0:
        return []
    if not _case_requires_positive_const_viscosity(root):
        return []
    suggested_mu = _suggest_const_transport_mu(text)
    evidence: dict[str, Any] = {
        "current_mu": mu,
        "required_condition": "positive dynamic viscosity for RAS/LES or wall-function startup",
        "recommended_tool": "normalize_const_transport_viscosity",
        "static_confidence": "transport_wall_function_startup_contract",
        "do_not_guess_value": suggested_mu is None,
    }
    if suggested_mu is not None:
        evidence["suggested_mu"] = suggested_mu
    return [
        ValidationFinding(
            type="thermophysical_const_transport_nonpositive_mu",
            severity="fatal",
            file=rel,
            location="mixture/transport/mu",
            message=(
                "const thermophysical transport has non-positive mu in a turbulent or wall-function case; "
                "OpenFOAM wall functions and turbulent transport require positive molecular viscosity"
            ),
            evidence=evidence,
        )
    ]


def _case_requires_positive_const_viscosity(root: Path) -> bool:
    for path in sorted((root / "constant").glob("turbulenceProperties*")):
        if not path.is_file() or path.name.endswith(".bak"):
            continue
        text = read_text(path)
        simulation_type = (primitive_entry(text, "simulationType") or "").strip()
        if simulation_type in {"RAS", "LES"}:
            return True
        if find_named_block(text, "RAS") or find_named_block(text, "LES"):
            return True
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return False
    for field_path in zero_dir.iterdir():
        if not field_path.is_file() or field_path.name.endswith(".bak"):
            continue
        try:
            field_text = read_text(field_path)
        except ToolError:
            continue
        if re.search(r"\b[A-Za-z0-9_:]*WallFunction\b", field_text):
            return True
    return False


def _suggest_const_transport_mu(text: str) -> float | None:
    mixture = find_named_block(text, "mixture")
    if not mixture:
        return None
    specie = find_named_block(mixture.body, "specie")
    thermodynamics = find_named_block(mixture.body, "thermodynamics")
    if not specie or not thermodynamics:
        return None
    mol_weight = _scalar_literal(primitive_entries(specie.body).get("molWeight"))
    cp = _scalar_literal(primitive_entries(thermodynamics.body).get("Cp"))
    if mol_weight is None or cp is None:
        return None
    if 27.0 <= mol_weight <= 30.5 and 900.0 <= cp <= 1100.0:
        return 1.8e-05
    return None


def _scalar_literal(raw: str | None) -> float | None:
    if raw is None:
        return None
    value = raw.strip().strip(";")
    if value.startswith("uniform "):
        value = value.split(None, 1)[1].strip()
    parts = value.split()
    if len(parts) == 2 and re.fullmatch(r"\[[^\]]+\]", parts[0]):
        value = parts[1]
    try:
        return float(value)
    except ValueError:
        return None


def _is_multiphase_compressible_interfoam_thermo(root: Path, text: str) -> bool:
    return _control_application(root) in {
        "compressibleInterFoam",
        "compressibleInterIsoFoam",
    } and _has_top_level_entry(text, "phases")


def _control_application(root: Path) -> str | None:
    control_dict = root / "system" / "controlDict"
    if not control_dict.is_file():
        return None
    return primitive_entry(read_text(control_dict), "application")


def _thermophysical_without_duplicate_thermotype(text: str) -> str:
    spans = _raw_named_block_spans(text, "thermoType")
    if len(spans) <= 1:
        return text
    complete_index = 0
    for index, block in enumerate(spans):
        entries = primitive_entries(block.body)
        if all(entry in entries for entry in THERMOTYPE_REQUIRED_ENTRIES):
            complete_index = index
            break
    remove_spans = [block for index, block in enumerate(spans) if index != complete_index]
    new_text = text
    for block in reversed(remove_spans):
        start = text.rfind("\n", 0, block.start) + 1
        end = block.end
        while end < len(text) and text[end] in " \t\r\n":
            end += 1
            if end < len(text) and text[end - 1] == "\n":
                break
        new_text = new_text[:start] + new_text[end:]
    return new_text


def _raw_named_block_spans(text: str, name: str) -> list[Any]:
    spans = []
    pattern = re.compile(rf"(?m)(^|\s)({re.escape(name)})\s*\{{")
    for match in pattern.finditer(text):
        name_start = match.start(2)
        if _raw_match_is_commented(text, name_start):
            continue
        open_brace = text.find("{", name_start)
        depth = 0
        for index in range(open_brace, len(text)):
            char = text[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    spans.append(type("_RawBlock", (), {"body": text[open_brace + 1 : index], "start": name_start, "end": index + 1})())
                    break
    return spans


def _raw_match_is_commented(text: str, position: int) -> bool:
    line_start = text.rfind("\n", 0, position) + 1
    if text.find("//", line_start, position) != -1:
        return True
    last_block_open = text.rfind("/*", 0, position)
    if last_block_open == -1:
        return False
    last_block_close = text.rfind("*/", 0, position)
    return last_block_close < last_block_open


def _sutherland_transport_findings(rel: str, text: str) -> list[ValidationFinding]:
    mixture = find_named_block(text, "mixture")
    transport = find_named_block(mixture.body, "transport") if mixture else None
    entries = primitive_entries(transport.body) if transport else {}
    missing = [entry for entry in ("As", "Ts") if entry not in entries]
    if not missing:
        return []
    return [
        ValidationFinding(
            type="thermophysical_sutherland_transport_entry_missing",
            severity="fatal",
            file=rel,
            location="mixture/transport",
            message=f"Sutherland transport requires entr{'y' if len(missing) == 1 else 'ies'}: {', '.join(missing)}",
            evidence={
                "missing_entries": missing,
                "required_entries": ["As", "Ts"],
                "recommended_tool": "patch_dictionary_block",
                "suggested_block_body": "As          1.4792e-06;\nTs          116;",
            },
        )
    ]


def _reacting_chemistry_file_findings(root: Path, rel: str, text: str) -> list[ValidationFinding]:
    normalized = Path(rel).as_posix()
    findings: list[ValidationFinding] = []
    if normalized == "constant/chemistryProperties":
        if find_named_block(text, "chemistry") is not None:
            findings.append(
                ValidationFinding(
                    type="dictionary_entry_expected_primitive",
                    severity="fatal",
                    file=rel,
                    location="chemistry",
                    message=(
                        "constant/chemistryProperties contains chemistry as a dictionary block; "
                        "OpenFOAM expects a primitive Switch entry such as 'chemistry on;'"
                    ),
                    evidence={
                        "entry_name": "chemistry",
                        "expected_type": "primitive",
                        "suggested_value": "on",
                        "recommended_tool": "patch_dictionary_entry",
                    },
                )
            )
        elif primitive_entry(text, "chemistry") is None:
            findings.append(
                ValidationFinding(
                    type="chemistry_properties_chemistry_switch_missing",
                    severity="fatal",
                    file=rel,
                    location="chemistry",
                    message="constant/chemistryProperties is missing the required chemistry Switch entry",
                    evidence={
                        "entry_name": "chemistry",
                        "expected_type": "primitive",
                        "suggested_value": "on",
                        "recommended_tool": "patch_dictionary_entry",
                    },
                )
            )
    if normalized == "constant/reactions" and not _has_top_level_entry(text, "species"):
        inferred_species = _infer_species_fields(root)
        findings.append(
            ValidationFinding(
                type="reactions_species_entry_missing",
                severity="fatal",
                file=rel,
                location="species",
                message="constant/reactions is missing the required species list entry",
                evidence={
                    "entry_name": "species",
                    "expected_type": "list",
                    "inferred_species": inferred_species,
                    "recommended_tool": "patch_dictionary_entry",
                },
            )
        )
    return findings


def _has_top_level_entry(text: str, key: str) -> bool:
    cleaned = strip_foam_comments(text)
    masked = _mask_nested_content(cleaned)
    return bool(re.search(rf"(?m)^[ \t]*{re.escape(key)}(?:[ \t]+|\s*\()", masked))


def _top_level_primitive_entry(text: str, key: str) -> str | None:
    return _top_level_primitive_entries(text).get(key)


def _top_level_primitive_entries(text: str) -> dict[str, str]:
    cleaned = strip_foam_comments(text)
    masked = _mask_nested_content(cleaned)
    return primitive_entries(re.sub(r";\s*", ";\n", masked))


def _top_level_primitive_values(text: str, key: str) -> list[str]:
    cleaned = strip_foam_comments(text)
    masked = _mask_nested_content(cleaned)
    return [
        match.group(1).strip()
        for match in re.finditer(rf"(?m)^[ \t]*{re.escape(key)}[ \t]+([^;{{}}\n]+);", masked)
    ]


def _is_plain_scalar_token(value: str | None) -> bool:
    if value is None:
        return False
    stripped = value.strip()
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", stripped):
        return False
    try:
        float(stripped)
    except ValueError:
        return False
    return True


def _mask_nested_content(text: str) -> str:
    chars = list(text)
    depth = 0
    for index, char in enumerate(chars):
        if char == "{":
            depth += 1
            continue
        if char == "}":
            depth = max(0, depth - 1)
            continue
        if depth > 0 and char != "\n":
            chars[index] = " "
    return "".join(chars)


def _infer_species_fields(root: Path) -> list[str]:
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return []
    non_species = {
        "U",
        "p",
        "p_rgh",
        "T",
        "h",
        "e",
        "rho",
        "phi",
        "k",
        "epsilon",
        "omega",
        "nut",
        "nuTilda",
        "alphat",
        "Ydefault",
    }
    species: list[str] = []
    for path in sorted(zero_dir.iterdir()):
        if not path.is_file() or path.name.endswith(".bak") or path.name in non_species:
            continue
        if re.fullmatch(r"[A-Z][A-Za-z0-9_]*", path.name):
            species.append(path.name)
    return species


def _thermophysical_energy_consistency_findings(root: Path) -> list[ValidationFinding]:
    thermo_path = root / "constant" / "thermophysicalProperties"
    fv_solution_path = root / "system" / "fvSolution"
    if not thermo_path.is_file() or not fv_solution_path.is_file():
        return []
    thermo_text = read_text(thermo_path)
    thermo_type = find_named_block(thermo_text, "thermoType")
    if not thermo_type:
        return []
    energy = primitive_entry(thermo_type.body, "energy")
    energy_variable = _energy_solver_variable(energy)
    if not energy_variable:
        return []
    fv_solution_text = read_text(fv_solution_path)
    solvers = find_named_block(fv_solution_text, "solvers")
    if solvers and _solver_block_covers_variable(solvers.body, energy_variable):
        return []
    return [
        ValidationFinding(
            type="thermophysical_energy_solver_mismatch",
            severity="warn",
            file="system/fvSolution",
            location=f"solvers/{energy_variable}",
            message=(
                f"thermoType energy {energy} suggests an fvSolution solver entry covering "
                f"{energy_variable}, but none was found"
            ),
            evidence={
                "thermo_energy": energy,
                "required_solver_variable": energy_variable,
                "thermophysical_file": "constant/thermophysicalProperties",
                "recommended_tool": "patch_dictionary_block",
                "static_confidence": "model_inferred_warning",
                "requires_reference_or_runtime_evidence": True,
            },
        )
    ]


def _thermophysical_field_consistency_findings(root: Path) -> list[ValidationFinding]:
    state = perfect_gas_sensible_internal_energy_state(root)
    if state is not None:
        current_min = _energy_profile_minimum(state.get("energy_profile", {}))
        if current_min is not None and current_min <= 0:
            current = _compact_energy_profile_for_message(state.get("energy_profile", {}))
            return [
                ValidationFinding(
                    type="thermophysical_internal_energy_nonpositive",
                    severity="fatal",
                    file="0/e",
                    location="internalField",
                    message=(
                        "perfectGas sensibleInternalEnergy startup has non-positive 0/e internalField; "
                        f"found {current}, while positive initialization from 0/T is required before solver startup"
                    ),
                    evidence={
                        **state,
                        "required_by": "OpenFOAM positive thermophysical startup state",
                        "static_confidence": "bounded_positive_temperature_internal_energy_contract",
                        "recommended_tool": "initialize_positive_thermo_internal_energy",
                        "safe_repair_hint": "Set 0/e internalField to positive Cv*T from the current 0/T profile.",
                    },
                )
            ]
    mismatch = perfect_gas_sensible_internal_energy_mismatch(root)
    if mismatch is None:
        return []
    current = _compact_energy_profile_for_message(mismatch.get("energy_profile", {}))
    expected = _compact_energy_profile_for_message(mismatch.get("expected_energy_profile", {}))
    current_min = _energy_profile_minimum(mismatch.get("energy_profile", {}))
    expected_min = _energy_profile_minimum(mismatch.get("expected_energy_profile", {}))
    if expected_min is not None and expected_min <= 0:
        if current_min is None or current_min > 0:
            return []
        return [
            ValidationFinding(
                type="thermophysical_internal_energy_nonpositive",
                severity="fatal",
                file="0/e",
                location="internalField",
                message=(
                    "perfectGas sensibleInternalEnergy startup has non-positive 0/e internalField; "
                    f"found {current}, while positive initialization from 0/T is required before solver startup"
                ),
                evidence={
                    **mismatch,
                    "required_by": "OpenFOAM positive thermophysical startup state",
                    "static_confidence": "bounded_positive_temperature_internal_energy_contract",
                    "recommended_tool": "initialize_positive_thermo_internal_energy",
                    "safe_repair_hint": "Set 0/e internalField to positive Cv*T from the current 0/T profile.",
                },
            )
        ]
    return [
        ValidationFinding(
            type="thermophysical_energy_temperature_mismatch",
            severity="fatal",
            file="0/e",
            location="internalField",
            message=(
                "perfectGas sensibleInternalEnergy requires 0/e internalField to be consistent with "
                "0/T and constant thermodynamics; found "
                f"{current}, expected {expected}"
            ),
            evidence={
                **mismatch,
                "required_by": "OpenFOAM perfectGas sensibleInternalEnergy thermodynamics",
                "static_confidence": "thermophysical_closed_form_contract",
                "recommended_tool": "reconcile_perfect_gas_energy_temperature",
                "safe_repair_hint": "Set 0/e internalField from the current 0/T profile and deterministic thermodynamics.",
            },
        )
    ]


def _compact_energy_profile_for_message(profile: object) -> str:
    if not isinstance(profile, dict):
        return "unknown energy profile"
    if profile.get("value") is not None:
        return f"e={float(profile['value']):.6g}"
    count = profile.get("count")
    low = profile.get("min")
    high = profile.get("max")
    if count is not None and low is not None and high is not None:
        return f"e profile count={count}, range=[{float(low):.6g}, {float(high):.6g}]"
    return "energy profile"


def _energy_profile_minimum(profile: object) -> float | None:
    if not isinstance(profile, dict):
        return None
    value = profile.get("min", profile.get("value"))
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _energy_solver_variable(energy: str | None) -> str | None:
    if not energy:
        return None
    normalized = energy.strip().strip(";")
    if normalized in {"sensibleEnthalpy", "absoluteEnthalpy"}:
        return "h"
    if normalized in {"sensibleInternalEnergy", "absoluteInternalEnergy"}:
        return "e"
    return None


def _solver_block_covers_variable(body: str, variable: str) -> bool:
    for block in named_blocks(body):
        name = block.name.strip().strip('"')
        if name == variable:
            return True
        try:
            if re.fullmatch(name, variable):
                return True
        except re.error:
            continue
    return False


def _candidate_dictionary_files(root: Path) -> list[Path]:
    candidates: list[Path] = []
    for directory in (root / "system", root / "constant", root / "0"):
        if not directory.is_dir():
            continue
        for path in sorted(item for item in directory.rglob("*") if item.is_file()):
            rel = path.relative_to(root).as_posix()
            if rel.startswith(("constant/polyMesh/", "polyMesh/")):
                continue
            if path.suffix in {".gz", ".bak"}:
                continue
            candidates.append(path)
    return candidates


def _control_dict_function_findings(root: Path) -> list[ValidationFinding]:
    findings = _control_dict_function_include_scope_findings(root)
    result = inspect_control_dict_functions(root)
    if result.status != "success":
        return findings
    artifacts = result.artifacts
    missing_assets = artifacts.get("missing_sampled_surface_assets") or []
    if not missing_assets:
        return findings
    sampled_objects = sorted(
        {
            str(item.get("sampled_object"))
            for item in missing_assets
            if item.get("sampled_object")
        }
    )
    findings.append(
        ValidationFinding(
            type="function_object_sampled_object_missing",
            severity="fatal",
            file="system/controlDict",
            location="functions",
            message="controlDict functions reference sampled surface objects whose source surface files are missing",
            evidence={
                "sampled_objects": sampled_objects,
                "missing_surface_assets": missing_assets,
                "sampled_references": artifacts.get("sampled_references", []),
                "recommended_tool": "inspect_control_dict_functions",
                "recommended_removal_blocks": artifacts.get("recommended_removal_blocks", []),
                "recommended_removal_actions": artifacts.get("recommended_removal_actions", []),
            },
        )
    )
    return findings


def _control_dict_function_include_scope_findings(root: Path) -> list[ValidationFinding]:
    control = root / "system" / "controlDict"
    if not control.is_file():
        return []
    text = read_text(control)
    cleaned = strip_foam_comments(text)
    functions = find_named_block(cleaned, "functions")
    function_span = (functions.start, functions.end) if functions else None
    findings: list[ValidationFinding] = []
    for match in re.finditer(r'(?m)^[ \t]*#include[ \t]+"([^"]+)"[ \t]*$', cleaned):
        include_name = match.group(1).strip()
        if not include_name or include_name.startswith("<") or include_name.startswith("/"):
            continue
        if function_span and function_span[0] <= match.start() < function_span[1]:
            continue
        include_path = (control.parent / include_name).resolve()
        if not include_path.is_file():
            continue
        include_text = read_text(include_path)
        function_object_names = [
            block.name
            for block in named_blocks(include_text)
            if block.name != "FoamFile"
            and primitive_entry(block.body, "type")
            and (
                "functionObject" in str(primitive_entry(block.body, "libs") or "")
                or primitive_entry(block.body, "type")
                in {"surfaces", "surfaceFieldValue", "fieldExpression", "wallHeatFlux", "pressure"}
            )
        ]
        if not function_object_names:
            continue
        line_number = cleaned[: match.start()].count("\n") + 1
        findings.append(
            ValidationFinding(
                type="control_dict_function_include_outside_functions",
                severity="fatal",
                file="system/controlDict",
                location=f"line {line_number}",
                message=(
                    f"controlDict includes local function-object file {include_name!r} outside the "
                    "functions block; move the include inside functions or remove the duplicate include"
                ),
                evidence={
                    "include": include_name,
                    "resolved_relative_path": f"system/{include_name}",
                    "function_objects": function_object_names,
                    "recommended_tool": "remove_dictionary_include",
                    "line": match.group(0).strip(),
                },
            )
        )
    return findings


def _fvoptions_zone_findings(root: Path) -> list[ValidationFinding]:
    cell_zones = _cell_zone_names(root)
    findings: list[ValidationFinding] = []
    for rel in ("system/fvOptions", "constant/fvOptions"):
        path = root / rel
        if not path.is_file():
            continue
        text = read_text(path)
        for block in named_blocks(text):
            if block.name == "FoamFile":
                continue
            selection_mode = primitive_entry(block.body, "selectionMode")
            cell_zone = primitive_entry(block.body, "cellZone")
            if selection_mode != "cellZone" or not cell_zone:
                continue
            if cell_zone in cell_zones:
                continue
            findings.append(
                ValidationFinding(
                    type="fvoptions_missing_cell_zone",
                    severity="fatal",
                    file=rel,
                    location=f"{block.name}/cellZone",
                    message=f"fvOptions block {block.name} references missing cellZone: {cell_zone}",
                    evidence={
                        "option_block": block.name,
                        "cell_zone": cell_zone,
                        "available_cell_zones": sorted(cell_zones),
                        "recommended_tool": "remove_missing_zone_fvoptions",
                    },
                )
            )
    return findings


OPENFOAM2406_POROSITY_MODELS = {
    "DarcyForchheimer",
    "fixedCoeff",
    "powerLaw",
    "powerLawLopesdaCosta",
    "solidification",
}


def _fvoptions_porosity_model_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for rel in ("system/fvOptions", "constant/fvOptions"):
        path = root / rel
        if not path.is_file():
            continue
        text = read_text(path)
        for block in named_blocks(text):
            if block.name == "FoamFile":
                continue
            entries = _top_level_primitive_entries(block.body)
            if entries.get("type") != "explicitPorositySource":
                continue
            coeffs = find_named_block(block.body, "explicitPorositySourceCoeffs")
            if coeffs is None:
                findings.append(
                    ValidationFinding(
                        type="fvoptions_porosity_coeffs_missing",
                        severity="fatal",
                        file=rel,
                        location=f"{block.name}/explicitPorositySourceCoeffs",
                        message=f"porosity fvOptions block {block.name} is missing explicitPorositySourceCoeffs",
                        evidence={
                            "option_block": block.name,
                            "recommended_tool": "normalize_openfoam2406_porosity_fvoptions",
                        },
                    )
                )
                continue
            model_type = _top_level_primitive_entry(coeffs.body, "type")
            normalized = _normalized_porosity_model_name(model_type)
            if model_type and normalized in OPENFOAM2406_POROSITY_MODELS and normalized != model_type:
                findings.append(
                    ValidationFinding(
                        type="fvoptions_porosity_model_alias",
                        severity="fatal",
                        file=rel,
                        location=f"{block.name}/explicitPorositySourceCoeffs/type",
                        message=(
                            f"porosity model type {model_type} is not an OpenFOAM 2406 model name; "
                            f"use {normalized}"
                        ),
                        evidence={
                            "option_block": block.name,
                            "current_model_type": model_type,
                            "expected_model_type": normalized,
                            "valid_model_types": sorted(OPENFOAM2406_POROSITY_MODELS),
                            "recommended_tool": "normalize_openfoam2406_porosity_fvoptions",
                        },
                    )
                )
                continue
            if model_type and model_type not in OPENFOAM2406_POROSITY_MODELS:
                findings.append(
                    ValidationFinding(
                        type="fvoptions_porosity_model_invalid",
                        severity="fatal",
                        file=rel,
                        location=f"{block.name}/explicitPorositySourceCoeffs/type",
                        message=(
                            f"porosity model type {model_type} is not valid for OpenFOAM 2406; "
                            f"valid types are {', '.join(sorted(OPENFOAM2406_POROSITY_MODELS))}"
                        ),
                        evidence={
                            "option_block": block.name,
                            "current_model_type": model_type,
                            "valid_model_types": sorted(OPENFOAM2406_POROSITY_MODELS),
                            "recommended_tool": "normalize_openfoam2406_porosity_fvoptions",
                        },
                    )
                )
                continue
            if model_type:
                continue
            inferred = _infer_porosity_model_from_coeffs(coeffs.body)
            findings.append(
                ValidationFinding(
                    type="fvoptions_porosity_model_missing",
                    severity="fatal",
                    file=rel,
                    location=f"{block.name}/explicitPorositySourceCoeffs/type",
                    message=f"porosity fvOptions block {block.name} is missing the inner porosity model type",
                    evidence={
                        "option_block": block.name,
                        "inferred_model_type": inferred,
                        "valid_model_types": sorted(OPENFOAM2406_POROSITY_MODELS),
                        "recommended_tool": "normalize_openfoam2406_porosity_fvoptions" if inferred else None,
                        "requires_reference_or_llm_judgment": inferred is None,
                    },
                )
            )
    return findings


def _fvoptions_porosity_layout_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for rel in ("system/fvOptions", "constant/fvOptions"):
        path = root / rel
        if not path.is_file():
            continue
        text = read_text(path)
        for block in named_blocks(text):
            if block.name == "FoamFile":
                continue
            entries = _top_level_primitive_entries(block.body)
            if entries.get("type") != "explicitPorositySource":
                continue
            coeffs = find_named_block(block.body, "explicitPorositySourceCoeffs")
            if coeffs is None:
                continue
            coeff_entries = _top_level_primitive_entries(coeffs.body)
            missing_in_coeffs = [
                key
                for key in ("selectionMode", "cellZone")
                if key in entries and key not in coeff_entries
            ]
            if missing_in_coeffs:
                findings.append(
                    ValidationFinding(
                        type="fvoptions_porosity_coeffs_layout_invalid",
                        severity="fatal",
                        file=rel,
                        location=f"{block.name}/explicitPorositySourceCoeffs",
                        message=(
                            f"porosity fvOptions block {block.name} keeps "
                            f"{', '.join(missing_in_coeffs)} outside explicitPorositySourceCoeffs"
                        ),
                        evidence={
                            "option_block": block.name,
                            "missing_entries_in_coeffs": missing_in_coeffs,
                            "recommended_tool": "normalize_openfoam2406_porosity_fvoptions",
                        },
                    )
                )
            darcy = find_named_block(coeffs.body, "DarcyForchheimerCoeffs")
            if coeff_entries.get("type") == "DarcyForchheimer" and darcy:
                for key in ("d", "f"):
                    value = _top_level_primitive_entry(darcy.body, key)
                    if _diagonal_tensor_vector_to_vector(value):
                        findings.append(
                            ValidationFinding(
                                type="fvoptions_porosity_darcy_tensor_vector_invalid",
                                severity="fatal",
                                file=rel,
                                location=f"{block.name}/explicitPorositySourceCoeffs/DarcyForchheimerCoeffs/{key}",
                                message=(
                                    f"DarcyForchheimer {key} coefficient in {block.name} is a 9-component "
                                    "tensor-style vector; OpenFOAM 2406 expects a 3-component vector"
                                ),
                                evidence={
                                    "option_block": block.name,
                                    "coefficient": key,
                                    "current_value": value,
                                    "expected_value": _diagonal_tensor_vector_to_vector(value),
                                    "recommended_tool": "normalize_openfoam2406_porosity_fvoptions",
                                },
                            )
                        )
    return findings


def _normalized_porosity_model_name(model_type: str | None) -> str | None:
    if model_type == "Darcy-Forchheimer":
        return "DarcyForchheimer"
    if model_type == "explicitFixedCoeff":
        return "fixedCoeff"
    return model_type


def _infer_porosity_model_from_coeffs(coeff_body: str) -> str | None:
    if find_named_block(coeff_body, "fixedCoeffCoeffs"):
        return "fixedCoeff"
    if _legacy_fixed_coeff_rows_are_diagonal(coeff_body):
        return "fixedCoeff"
    entries = _top_level_primitive_entries(coeff_body)
    if {"d", "f"}.issubset(entries):
        return "DarcyForchheimer"
    return None


def _diagonal_tensor_vector_to_vector(value: str | None) -> str | None:
    if not value:
        return None
    numbers = _last_parenthesized_numbers(value)
    if numbers is None or len(numbers) != 9:
        return None
    tolerance = 1e-12
    off_diagonal = (numbers[1], numbers[2], numbers[3], numbers[5], numbers[6], numbers[7])
    if any(abs(item) > tolerance for item in off_diagonal):
        return None
    return "(" + " ".join(f"{item:g}" for item in (numbers[0], numbers[4], numbers[8])) + ")"


def _legacy_fixed_coeff_rows_are_diagonal(coeff_body: str) -> bool:
    entries = _top_level_primitive_entries(coeff_body)
    required = ("d0", "d1", "d2", "f0", "f1", "f2")
    if not all(key in entries for key in required):
        return False
    rows = {key: _last_parenthesized_numbers(entries[key]) for key in required}
    if any(value is None for value in rows.values()):
        return False
    assert all(value is not None for value in rows.values())
    return _rows_are_diagonal(rows["d0"], rows["d1"], rows["d2"]) and _rows_are_diagonal(
        rows["f0"], rows["f1"], rows["f2"]
    )


def _last_parenthesized_vector(value: str) -> tuple[float, float, float] | None:
    numbers = _last_parenthesized_numbers(value)
    if numbers is None or len(numbers) != 3:
        return None
    return (numbers[0], numbers[1], numbers[2])


def _last_parenthesized_numbers(value: str) -> tuple[float, ...] | None:
    matches = re.findall(r"\(([^()]*)\)", value)
    if not matches:
        return None
    parts = matches[-1].split()
    if len(parts) < 3:
        return None
    try:
        return tuple(float(part) for part in parts)
    except ValueError:
        return None


def _rows_are_diagonal(
    row0: tuple[float, ...],
    row1: tuple[float, ...],
    row2: tuple[float, ...],
) -> bool:
    tolerance = 1e-12
    off_diagonal = (row0[1], row0[2], row1[0], row1[2], row2[0], row2[1])
    return all(abs(value) <= tolerance for value in off_diagonal)


def _thermal_shell_initial_field_findings(root: Path) -> list[ValidationFinding]:
    t_path = root / "0" / "T"
    if not t_path.is_file():
        return []
    text = read_text(t_path)
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        if entries.get("type") != "compressible::thermalShell":
            continue
        region = entries.get("region")
        if not region:
            continue
        missing = [
            f"0/finite-area/{field}_{region}"
            for field in ("Ts", "h")
            if not (root / "0" / "finite-area" / f"{field}_{region}").is_file()
        ]
        if not missing:
            continue
        findings.append(
            ValidationFinding(
                type="thermal_shell_initial_fields_missing",
                severity="fatal",
                file="0/finite-area",
                location=f"0/T/boundaryField/{block.name}",
                message=(
                    f"thermalShell region {region} requires finite-area initial fields: "
                    + ", ".join(missing)
                ),
                evidence={
                    "region": region,
                    "missing_fields": missing,
                    "source_field": "0/T",
                    "source_patch": block.name,
                    "recommended_tool": "materialize_thermal_shell_initial_fields",
                    "static_confidence": "thermalShell_region_contract",
                },
            )
        )
    return findings


def _fvdom_initial_field_findings(root: Path) -> list[ValidationFinding]:
    if not _case_uses_fvdom(root) or (root / "0" / "IDefault").is_file():
        return []
    return [
        ValidationFinding(
            type="fvdom_radiation_intensity_field_missing",
            severity="fatal",
            file="0/IDefault",
            location="constant/radiationProperties/radiationModel",
            message="fvDOM radiation requires the initial radiation intensity field 0/IDefault",
            evidence={
                "missing_field": "0/IDefault",
                "required_dimensions": "[1 0 -3 0 0 0 0]",
                "recommended_tool": "materialize_fvdom_radiation_intensity_field",
                "static_confidence": "fvDOM_radiation_initial_field_contract",
            },
        )
    ]


def _case_uses_fvdom(root: Path) -> bool:
    radiation = root / "constant" / "radiationProperties"
    return radiation.is_file() and bool(re.search(r"\bradiationModel\s+fvDOM\s*;", read_text(radiation)))


def _fvschemes_local_blended_findings(root: Path) -> list[ValidationFinding]:
    path = root / "system" / "fvSchemes"
    if not path.is_file():
        return []
    text = read_text(path)
    div_schemes = find_named_block(text, "divSchemes")
    if not div_schemes:
        return []
    findings: list[ValidationFinding] = []
    for key, scheme in _inline_aware_primitive_entries(div_schemes.body).items():
        if "localBlended" not in scheme:
            continue
        factor_fields = _local_blended_factor_fields(key, scheme)
        missing = [field for field in factor_fields if not _case_defines_or_generates_field(root, field)]
        if not missing:
            continue
        findings.append(
            ValidationFinding(
                type="fvschemes_local_blended_factor_missing",
                severity="fatal",
                file="system/fvSchemes",
                location=f"divSchemes/{key}",
                message=(
                    f"divSchemes entry {key} uses localBlended but the required blending factor "
                    f"field is not present or generated: {', '.join(missing)}"
                ),
                evidence={
                    "scheme_key": key,
                    "scheme": scheme,
                    "missing_factor_fields": missing,
                    "required_by": "OpenFOAM localBlended div-scheme runtime lookup",
                    "static_confidence": "openfoam_must_read_contract",
                    "recommended_tool": "patch_dictionary_entry",
                    "safe_repair_hint": (
                        "Replace localBlended with a bounded scheme that does not require an "
                        "external blending-factor field, unless a valid factor field is created."
                    ),
                },
            )
        )
    return findings


def _local_blended_factor_fields(key: str, scheme: str) -> list[str]:
    explicit = sorted(set(re.findall(r"\b([A-Za-z_][\w.]*BlendingFactor)\b", scheme)))
    if explicit:
        return explicit
    match = re.match(r"\s*div\s*\(\s*[^,()]+\s*,\s*([A-Za-z_][\w.]*)", key)
    if match:
        return [f"{match.group(1)}BlendingFactor"]
    return ["localBlendingFactor"]


def _case_defines_or_generates_field(root: Path, field_name: str) -> bool:
    for directory_name in ("0", "constant"):
        candidate = root / directory_name / field_name
        if candidate.is_file():
            return True
    for rel in ("system/controlDict", "system/fvOptions", "constant/fvOptions"):
        path = root / rel
        if path.is_file() and re.search(rf"(?<![\w.]){re.escape(field_name)}(?![\w.])", read_text(path)):
            return True
    return False


def _stale_refinement_level_findings(root: Path) -> list[ValidationFinding]:
    boundary_path = find_mesh_boundary_file(root)
    poly_mesh = boundary_path.parent if boundary_path else root / "constant" / "polyMesh"
    findings: list[ValidationFinding] = []
    severity = "fatal" if _uses_dynamic_refine_mesh(root) else "warn"
    point_level = poly_mesh / "pointLevel"
    if point_level.is_file():
        level_count = _foam_label_list_declared_count(point_level)
        point_count = _foam_label_list_declared_count(poly_mesh / "points")
        if level_count is not None and point_count is not None and level_count != point_count:
            findings.append(
                _stale_refinement_level_finding(
                    rel=point_level.relative_to(root).as_posix(),
                    level_object="pointLevel",
                    level_count=level_count,
                    expected_count=point_count,
                    expected_source="constant/polyMesh/points",
                    severity=severity,
                )
            )
    cell_level = poly_mesh / "cellLevel"
    if cell_level.is_file():
        level_count = _foam_label_list_declared_count(cell_level)
        cell_count = _poly_mesh_cell_count(poly_mesh)
        if level_count is not None and cell_count is not None and level_count != cell_count:
            findings.append(
                _stale_refinement_level_finding(
                    rel=cell_level.relative_to(root).as_posix(),
                    level_object="cellLevel",
                    level_count=level_count,
                    expected_count=cell_count,
                    expected_source="constant/polyMesh/owner+neighbour",
                    severity=severity,
                )
            )
    return findings


def _uses_dynamic_refine_mesh(root: Path) -> bool:
    dynamic_mesh = root / "constant" / "dynamicMeshDict"
    if not dynamic_mesh.is_file():
        return False
    text = strip_foam_comments(read_text(dynamic_mesh))
    dynamic_fv_mesh = primitive_entry(text, "dynamicFvMesh")
    return dynamic_fv_mesh == "dynamicRefineFvMesh" or "dynamicRefineFvMeshCoeffs" in text


def _stale_refinement_level_finding(
    *,
    rel: str,
    level_object: str,
    level_count: int,
    expected_count: int,
    expected_source: str,
    severity: str,
) -> ValidationFinding:
    return ValidationFinding(
        type="stale_refinement_level_file",
        severity=severity,
        file=rel,
        location=level_object,
        message=(
            f"{level_object} has {level_count} entries but the current mesh has {expected_count}; "
            "this indicates stale dynamicRefineFvMesh refinement-level data from a different mesh"
        ),
        evidence={
            "level_object": level_object,
            "level_count": level_count,
            "expected_count": expected_count,
            "expected_count_source": expected_source,
            "recommended_tool": "remove_stale_refinement_level_files",
            "safe_repair_hint": (
                "Remove stale cellLevel/pointLevel files only when their entry count does not match "
                "the current mesh; OpenFOAM can regenerate consistent refinement levels."
            ),
        },
    )


def _foam_label_list_declared_count(path: Path) -> int | None:
    if not path.is_file():
        return None
    text = read_text(path)
    match = re.search(r"(?:^|[;}\n])\s*(\d+)\s*\(", strip_foam_comments(text))
    if not match:
        return None
    return int(match.group(1))


def _poly_mesh_cell_count(poly_mesh: Path) -> int | None:
    maxima: list[int] = []
    for name in ("owner", "neighbour"):
        path = poly_mesh / name
        if not path.is_file():
            continue
        value = _foam_label_list_max_value(path)
        if value is not None:
            maxima.append(value)
    if not maxima:
        return None
    return max(maxima) + 1


def _foam_label_list_max_value(path: Path) -> int | None:
    text = strip_foam_comments(read_text(path))
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        return None
    values = [int(match.group(0)) for match in re.finditer(r"\b\d+\b", text[start + 1 : end])]
    return max(values) if values else None


def _fvsolution_pressure_control_findings(root: Path) -> list[ValidationFinding]:
    control_dict = root / "system" / "controlDict"
    fv_solution = root / "system" / "fvSolution"
    if not control_dict.is_file() or not fv_solution.is_file():
        return []
    application = primitive_entry(read_text(control_dict), "application")
    text = read_text(fv_solution)
    findings: list[ValidationFinding] = []
    for block_name in ("SIMPLE", "PIMPLE", "PISO"):
        block = find_named_block(text, block_name)
        if not block:
            continue
        p_ref_cell = _top_level_primitive_entry(block.body, "pRefCell")
        p_ref_point = _top_level_primitive_entry(block.body, "pRefPoint")
        p_ref_value = _top_level_primitive_entry(block.body, "pRefValue")
        top_ref_cell = _top_level_primitive_entry(text, "pRefCell")
        top_ref_point = _top_level_primitive_entry(text, "pRefPoint")
        top_ref_value = _top_level_primitive_entry(text, "pRefValue")
        pressure_without_fixed_reference = _pressure_field_has_no_fixed_reference_boundary(root, "p")
        needs_reference = (
            application == "rhoSimpleFoam"
            or bool(top_ref_cell or top_ref_point or top_ref_value)
            or pressure_without_fixed_reference
        )
        if not needs_reference:
            continue
        if not p_ref_cell and not p_ref_point:
            findings.append(
                ValidationFinding(
                    type="fvsolution_pressure_reference_missing",
                    severity="fatal",
                    file="system/fvSolution",
                    location=block_name,
                    message=(
                        f"{block_name} controls should define pRefCell or pRefPoint before solver execution "
                        "when pressure has no fixed reference boundary"
                    ),
                    evidence={
                        "required_any": ["pRefCell", "pRefPoint"],
                        "top_level_pRefCell": top_ref_cell,
                        "top_level_pRefPoint": top_ref_point,
                        "pressure_field_has_no_fixed_reference_boundary": pressure_without_fixed_reference,
                        "recommended_tool": "ensure_pressure_reference_cell",
                    },
                )
            )
        if not p_ref_value:
            findings.append(
                ValidationFinding(
                    type="fvsolution_pressure_reference_missing",
                    severity="fatal",
                    file="system/fvSolution",
                    location=f"{block_name}/pRefValue",
                    message=f"{block_name} controls should define pRefValue before solver execution",
                    evidence={
                        "required_entry": "pRefValue",
                        "top_level_pRefValue": top_ref_value,
                        "pressure_field_has_no_fixed_reference_boundary": pressure_without_fixed_reference,
                        "recommended_tool": "ensure_pressure_reference_cell",
                    },
                )
            )
        for entry in ("pMin", "pMax", "pMinFactor", "pMaxFactor"):
            values = _top_level_primitive_values(block.body, entry)
            if len(values) > 1:
                findings.append(
                    ValidationFinding(
                        type="fvsolution_pressure_control_duplicate_entry",
                        severity="fatal",
                        file="system/fvSolution",
                        location=f"{block_name}/{entry}",
                        message=(
                            f"{block_name}/{entry} appears multiple times; OpenFOAM will use only one value "
                            "and repair loops can leave contradictory pressure-control state"
                        ),
                        evidence={
                            "entry": entry,
                            "values": values,
                            "recommended_tool": "normalize_rhosimplefoam_pressure_controls"
                            if application == "rhoSimpleFoam"
                            else "patch_dictionary_block",
                            "expected_form": f"{entry} <scalar>;",
                        },
                    )
                )
            for value in values:
                if _is_plain_scalar_token(value):
                    continue
                findings.append(
                    ValidationFinding(
                        type="fvsolution_pressure_control_scalar_invalid",
                        severity="fatal",
                        file="system/fvSolution",
                        location=f"{block_name}/{entry}",
                        message=(
                            f"{block_name}/{entry} must be a plain scalar token; found {value!r}. "
                            "Dimensioned scalars, duplicated key tokens, and dictionary fragments fail OpenFOAM scalar parsing."
                        ),
                        evidence={
                            "entry": entry,
                            "value": value,
                            "recommended_tool": "normalize_rhosimplefoam_pressure_controls"
                            if application == "rhoSimpleFoam"
                            else "patch_dictionary_block",
                            "expected_form": f"{entry} <scalar>;",
                        },
                    )
                )
    if application not in {"rhoSimpleFoam"}:
        return findings
    simple = find_named_block(text, "SIMPLE")
    if not simple:
        return findings
    p_ref_value = primitive_entry(simple.body, "pRefValue")
    for legacy_entry, preferred_entries in {
        "rhoMin": ["pMin", "pMinFactor"],
        "rhoMax": ["pMax", "pMaxFactor"],
    }.items():
        legacy_value = primitive_entry(simple.body, legacy_entry)
        if not legacy_value:
            continue
        if any(primitive_entry(simple.body, entry) for entry in preferred_entries):
            continue
        findings.append(
            ValidationFinding(
                type="fvsolution_pressure_control_legacy_density_limit",
                severity="fatal",
                file="system/fvSolution",
                location=f"SIMPLE/{legacy_entry}",
                message=(
                    f"rhoSimpleFoam SIMPLE uses legacy {legacy_entry}; OpenFOAM 2406 can fail when reference "
                    f"density cannot be evaluated, so use {' or '.join(preferred_entries)} instead"
                ),
                evidence={
                    "legacy_entry": legacy_entry,
                    "legacy_value": legacy_value,
                    "preferred_entries": preferred_entries,
                    "recommended_tool": "patch_dictionary_block",
                },
            )
        )
    factor_entries = ["pMinFactor", "pMaxFactor"]
    if any(primitive_entry(simple.body, entry) for entry in factor_entries) and _is_zero_scalar(p_ref_value):
        findings.append(
            ValidationFinding(
                type="fvsolution_pressure_reference_zero_with_factor",
                severity="fatal",
                file="system/fvSolution",
                location="SIMPLE/pRefValue",
                message="rhoSimpleFoam pressure factor limits require a non-zero absolute pRefValue",
                evidence={
                    "pRefValue": p_ref_value,
                    "factor_entries": [entry for entry in factor_entries if primitive_entry(simple.body, entry)],
                    "recommended_tool": "patch_dictionary_block",
                },
            )
        )
    return findings


_PRESSURE_FIXED_REFERENCE_PATCH_TYPES = {
    "fixedValue",
    "uniformFixedValue",
    "timeVaryingUniformFixedValue",
    "codedFixedValue",
    "totalPressure",
    "prghTotalPressure",
    "fixedMeanValue",
}


def _pressure_field_has_no_fixed_reference_boundary(root: Path, field_name: str) -> bool:
    field_path = root / "0" / field_name
    if not field_path.is_file():
        return False
    boundary = find_named_block(read_text(field_path), "boundaryField")
    if not boundary:
        return False
    patch_blocks = [block for block in named_blocks(boundary.body) if block.name not in {"FoamFile", "boundaryField"}]
    if not patch_blocks:
        return False
    for patch in patch_blocks:
        entries = _inline_aware_primitive_entries(patch.body)
        if entries.get("type") in _PRESSURE_FIXED_REFERENCE_PATCH_TYPES:
            return False
    return True


def _fvsolution_final_solver_findings(root: Path) -> list[ValidationFinding]:
    fv_solution = root / "system" / "fvSolution"
    if not fv_solution.is_file():
        return []
    text = read_text(fv_solution)
    if not (find_named_block(text, "PIMPLE") or find_named_block(text, "PISO")):
        return []
    solvers = find_named_block(text, "solvers")
    if not solvers:
        return []
    solver_keys = [block.name.strip('"') for block in named_blocks(solvers.body)]
    if not solver_keys:
        return []
    application = _control_application(root)
    candidate_fields = ["p", "U", "k", "epsilon", "omega", "R", "nuTilda"]
    if application in {"compressibleInterFoam", "compressibleInterIsoFoam"}:
        candidate_fields.remove("U")
    missing: list[str] = []
    present: list[str] = []
    for field in candidate_fields:
        if not any(_solver_key_covers_field(key, field) for key in solver_keys):
            continue
        final_name = f"{field}Final"
        if any(_solver_key_covers_field(key, final_name) for key in solver_keys):
            present.append(final_name)
            continue
        missing.append(final_name)
    if not missing:
        return []
    return [
        ValidationFinding(
            type="fvsolution_missing_final_solver",
            severity="fatal",
            file="system/fvSolution",
            location="solvers",
            message=(
                "pimpleFoam/PIMPLE fvSolution defines base solver entries but is missing matching "
                "Final solver entries; OpenFOAM can fail with Entry '<field>Final' not found"
            ),
            evidence={
                "missing_entries": missing,
                "present_final_entries": present,
                "solver_keys": solver_keys,
                "recommended_tool": "normalize_fvsolution_solver_blocks",
            },
        )
    ]


COMBINED_PRECONDITIONER_SOLVER_TOKENS = {
    "DILUPBiCGStab": ("PBiCGStab", "DILU"),
    "DILUPBiCG": ("PBiCG", "DILU"),
    "DICPCG": ("PCG", "DIC"),
    "FDICPCG": ("PCG", "FDIC"),
}

SYMMETRIC_SOLVERS = {"PCG"}
SYMMETRIC_INCOMPATIBLE_PRECONDITIONERS = {"DILU"}


def _solver_block_targets_pressure(name: str) -> bool:
    cleaned = name.strip().strip('"')
    if cleaned in {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal"}:
        return True
    if "p" not in cleaned:
        return False
    return bool(re.search(r"(^|[|()])p(?:Final)?($|[|()])", cleaned))


def _fvsolution_solver_compatibility_findings(root: Path) -> list[ValidationFinding]:
    fv_solution = root / "system" / "fvSolution"
    if not fv_solution.is_file():
        return []
    solvers = find_named_block(read_text(fv_solution), "solvers")
    if not solvers:
        return []
    findings: list[ValidationFinding] = []
    solver_blocks = named_blocks(solvers.body)
    for block in solver_blocks:
        entries, inherited_from = _effective_fvsolution_solver_entries(block, solver_blocks)
        solver = entries.get("solver")
        if not solver or solver.startswith("$"):
            continue
        if solver in COMBINED_PRECONDITIONER_SOLVER_TOKENS:
            recommended_solver, recommended_preconditioner = COMBINED_PRECONDITIONER_SOLVER_TOKENS[solver]
            findings.append(
                ValidationFinding(
                    type="fvsolution_combined_solver_preconditioner_token",
                    severity="fatal",
                    file="system/fvSolution",
                    location=f"solvers/{block.name}/solver",
                    message=(
                        f"solver entry {block.name} uses combined token {solver}; OpenFOAM expects "
                        "solver and preconditioner as separate primitive entries"
                    ),
                    evidence={
                        "solver_block": block.name,
                        "current_solver": solver,
                        "recommended_solver": recommended_solver,
                        "recommended_preconditioner": recommended_preconditioner,
                        "recommended_tool": "normalize_fvsolution_solver_blocks",
                        **({"inherited_from": inherited_from} if inherited_from else {}),
                    },
                )
            )
            continue
        preconditioner = entries.get("preconditioner")
        if solver in SYMMETRIC_SOLVERS and preconditioner in SYMMETRIC_INCOMPATIBLE_PRECONDITIONERS:
            findings.append(
                ValidationFinding(
                    type="fvsolution_solver_preconditioner_incompatible",
                    severity="fatal",
                    file="system/fvSolution",
                    location=f"solvers/{block.name}/preconditioner",
                    message=(
                        f"solver entry {block.name} uses symmetric solver {solver} with asymmetric "
                        f"preconditioner {preconditioner}"
                    ),
                    evidence={
                        "solver_block": block.name,
                        "solver": solver,
                        "preconditioner": preconditioner,
                        "recommended_preconditioner": "DIC",
                        "recommended_tool": "normalize_fvsolution_solver_blocks",
                        **({"inherited_from": inherited_from} if inherited_from else {}),
                    },
                )
            )
    return findings


def _effective_fvsolution_solver_entries(
    block: Any,
    solver_blocks: list[Any],
) -> tuple[dict[str, str], str | None]:
    entries = primitive_entries(block.body)
    inherited_from: str | None = None
    for macro_name in re.findall(r"(?m)^\s*\$([A-Za-z_][\w.\-]*)\s*;", strip_foam_comments(block.body)):
        source = _find_fvsolution_solver_macro_source(macro_name, solver_blocks, exclude=block.name)
        if source is None:
            continue
        inherited_from = source.name
        inherited_entries, _ = _effective_fvsolution_solver_entries(source, solver_blocks)
        return {**inherited_entries, **entries}, inherited_from
    return entries, inherited_from


def _find_fvsolution_solver_macro_source(
    macro_name: str,
    solver_blocks: list[Any],
    *,
    exclude: str,
) -> Any | None:
    for block in solver_blocks:
        if block.name == exclude:
            continue
        if block.name == macro_name:
            return block
    for block in solver_blocks:
        if block.name == exclude:
            continue
        if _solver_block_name_matches_field(block.name, macro_name):
            return block
    return None


def _solver_block_name_matches_field(block_name: str, field_name: str) -> bool:
    cleaned = block_name.strip().strip('"')
    if cleaned == field_name:
        return True
    if not any(char in cleaned for char in "()|[]+*?"):
        return False
    try:
        return re.fullmatch(cleaned, field_name) is not None
    except re.error:
        return False


TURBULENCE_TRANSPORT_FIELDS = {"k", "epsilon", "omega", "nuTilda", "R", "v2", "f"}


def _turbulence_transport_numerics_findings(root: Path) -> list[ValidationFinding]:
    if _phase_names(root):
        return []
    source_file, turbulence_text = _single_phase_turbulence_source(root)
    if not source_file or not turbulence_text:
        return []
    required = _required_single_phase_turbulence_fields(
        turbulence_text,
        compressible=(root / "constant" / "thermophysicalProperties").is_file(),
    )
    required_transport = sorted(field for field in required if field in TURBULENCE_TRANSPORT_FIELDS)
    if not required_transport:
        return []
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return []
    existing_transport = [field for field in required_transport if (zero_dir / field).is_file()]
    if not existing_transport:
        return []

    findings: list[ValidationFinding] = []
    fv_schemes = root / "system" / "fvSchemes"
    if fv_schemes.is_file():
        text = read_text(fv_schemes)
        div_schemes = find_named_block(text, "divSchemes")
        if div_schemes:
            missing_schemes = [
                field for field in existing_transport if not _div_scheme_covers_field(div_schemes.body, field)
            ]
        else:
            missing_schemes = existing_transport
        if missing_schemes:
            findings.append(
                ValidationFinding(
                    type="fvschemes_missing_turbulence_transport_div_scheme",
                    severity="fatal",
                    file="system/fvSchemes",
                    location="divSchemes",
                    message=(
                        "RAS/LES turbulence transport fields are present but fvSchemes lacks required "
                        "div(phi,<field>) entries: " + ", ".join(missing_schemes)
                    ),
                    evidence={
                        "source": source_file,
                        "missing_entries": [f"div(phi,{field})" for field in missing_schemes],
                        "required_by": "OpenFOAM turbulence transport equation lookup",
                        "static_confidence": "openfoam_must_read_contract",
                        "recommended_tool": "normalize_turbulence_transport_numerics",
                    },
                )
            )

    fv_solution = root / "system" / "fvSolution"
    if fv_solution.is_file():
        text = read_text(fv_solution)
        solvers = find_named_block(text, "solvers")
        solver_keys = [block.name.strip('"') for block in named_blocks(solvers.body)] if solvers else []
        missing_solvers = [
            field for field in existing_transport if not any(_solver_key_covers_field(key, field) for key in solver_keys)
        ]
        if missing_solvers:
            findings.append(
                ValidationFinding(
                    type="fvsolution_missing_turbulence_transport_solver",
                    severity="fatal",
                    file="system/fvSolution",
                    location="solvers",
                    message=(
                        "RAS/LES turbulence transport fields are present but fvSolution lacks solver entries for: "
                        + ", ".join(missing_solvers)
                    ),
                    evidence={
                        "source": source_file,
                        "missing_entries": missing_solvers,
                        "required_by": "OpenFOAM turbulence transport equation lookup",
                        "static_confidence": "openfoam_must_read_contract",
                        "recommended_tool": "normalize_turbulence_transport_numerics",
                    },
                )
            )
    findings.extend(_rans_wall_distance_contract_findings(root, source_file, turbulence_text))
    return findings


def _rans_wall_distance_contract_findings(
    root: Path,
    source_file: str,
    turbulence_text: str,
) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(turbulence_text)
    if primitive_entry(cleaned, "simulationType") != "RAS":
        return []
    model = _turbulence_model_name(cleaned, "RAS")
    contract = rans_model_contract(model)
    if not contract or not contract.requires_wall_dist:
        return []
    fv_schemes = root / "system" / "fvSchemes"
    if not fv_schemes.is_file():
        return []
    wall_dist = find_named_block(read_text(fv_schemes), "wallDist")
    method = primitive_entry(wall_dist.body, "method") if wall_dist else None
    if method:
        return []
    return [
        ValidationFinding(
            type="fvschemes_missing_wall_distance_method",
            severity="fatal",
            file="system/fvSchemes",
            location="wallDist/method",
            message=(
                f"RAS model {model or '<unknown>'} requires wall distance lookup, but "
                "system/fvSchemes lacks wallDist/method"
            ),
            evidence={
                "source": source_file,
                "simulationType": "RAS",
                "RASModel": model,
                "model_family": contract.family,
                "missing_entry": "wallDist/method",
                "suggested_method": "meshWave",
                "required_by": "OpenFOAM wall-distance turbulence model contract",
                "static_confidence": "openfoam_must_read_contract",
                "recommended_tool": "normalize_turbulence_transport_numerics",
            },
        )
    ]


def _div_scheme_covers_field(div_schemes_body: str, field: str) -> bool:
    entries = _inline_aware_primitive_entries(div_schemes_body)
    if entries.get("default") and entries["default"].strip() != "none":
        return True
    wanted = f"div(phi,{field})"
    return wanted in entries or f'"{wanted}"' in entries


def _solver_key_covers_field(key: str, field: str) -> bool:
    candidate = key.strip().strip('"')
    if candidate == field:
        return True
    if not any(char in candidate for char in "().*|"):
        return False
    try:
        return re.fullmatch(candidate, field) is not None
    except re.error:
        return False


def _is_zero_scalar(value: str | None) -> bool:
    if value is None:
        return False
    try:
        return float(value) == 0.0
    except ValueError:
        return False


def _cell_zone_names(root: Path) -> set[str]:
    path = root / "constant" / "polyMesh" / "cellZones"
    if not path.is_file():
        return set()
    text = read_text(path)
    names = {
        block.name
        for block in named_blocks(text)
        if block.name != "FoamFile"
    }
    for match in re.finditer(r"\bnames\s+\d+\s*\(([^)]*)\)", text):
        names.update(item for item in re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*", match.group(1)))
    names.update(
        match.group(1)
        for match in re.finditer(
            r"(?:^|[\n(])\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\{\s*type\s+cellZone\s*;",
            text,
        )
        if match.group(1) != "FoamFile"
    )
    return names


def _mesh_patches(root: Path, findings: list[ValidationFinding]) -> dict[str, str | None]:
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        return {}
    patches = parse_boundary_file(read_text(boundary_path))
    if not patches:
        findings.append(
            ValidationFinding(
                type="parse_error",
                severity="fatal",
                file="constant/polyMesh/boundary",
                message="could not parse mesh boundary patches",
            )
        )
    order_finding = _mesh_boundary_startface_order_finding(patches)
    if order_finding:
        findings.append(order_finding)
    return {str(item["name"]): item["type"] for item in patches}


def _mesh_boundary_startface_order_finding(patches: list[dict[str, str | int | None]]) -> ValidationFinding | None:
    numeric_patches = [item for item in patches if isinstance(item.get("startFace"), int)]
    if len(numeric_patches) != len(patches):
        return None
    ordered = [str(item["name"]) for item in numeric_patches]
    sorted_patches = sorted(numeric_patches, key=lambda item: int(item["startFace"]))
    sorted_order = [str(item["name"]) for item in sorted_patches]
    if ordered == sorted_order:
        return None
    return ValidationFinding(
        type="mesh_boundary_startface_order",
        severity="fatal",
        file="constant/polyMesh/boundary",
        location="polyBoundaryMesh",
        message="mesh boundary patch blocks are not ordered by startFace, which can make OpenFOAM report patch-face inconsistency",
        evidence={
            "original_order": [
                {"name": item["name"], "startFace": item["startFace"], "nFaces": item.get("nFaces")}
                for item in numeric_patches
            ],
            "sorted_order": [
                {"name": item["name"], "startFace": item["startFace"], "nFaces": item.get("nFaces")}
                for item in sorted_patches
            ],
            "recommended_tool": "sort_poly_mesh_boundary_by_start_face",
        },
    )


def _field_boundary_findings(root: Path, mesh_patches: dict[str, str | None]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    zero_dir = root / "0"
    if not zero_dir.is_dir() or not mesh_patches:
        return findings
    mesh_patch_names = set(mesh_patches)
    for field_path in sorted(path for path in zero_dir.iterdir() if path.is_file() and path.suffix != ".bak"):
        finding_start = len(findings)
        rel = field_path.relative_to(root).as_posix()
        if _is_field_include_fragment(rel):
            continue
        raw_text = read_text(field_path)
        expanded_text = expand_field_local_includes(field_path, raw_text)
        findings.extend(_internal_field_syntax_findings(rel, expanded_text))
        boundary = parse_boundary_field(expanded_text)
        if not boundary:
            findings.append(
                ValidationFinding(
                    type="missing_boundary_field",
                    severity="warn",
                    file=rel,
                    message=f"field file has no parseable boundaryField: {rel}",
                )
            )
            continue
        findings.extend(_anonymous_nested_patch_body_findings(rel, expanded_text))
        implicit_patches = implicit_constraint_patches(mesh_patches, raw_text)
        missing = sorted(
            patch_name
            for patch_name in mesh_patch_names
            if patch_name not in implicit_patches and not _is_patch_covered(patch_name, boundary)
        )
        extra = sorted(
            patch_name
            for patch_name in boundary
            if not _boundary_entry_matches_mesh_patch(patch_name, mesh_patch_names)
        )
        if missing:
            findings.append(
                ValidationFinding(
                    type="boundary_field_inconsistent",
                    severity="fatal",
                    file=rel,
                    location="boundaryField",
                    message=f"field is missing mesh patches: {', '.join(missing)}",
                    evidence={"missing_patches": missing},
                )
            )
        if extra:
            findings.append(
                ValidationFinding(
                    type="boundary_field_inconsistent",
                    severity="warn",
                    file=rel,
                    location="boundaryField",
                    message=f"field contains patches not present in mesh: {', '.join(extra)}",
                    evidence={"extra_patches": extra},
                )
            )
        findings.extend(_duplicate_include_patch_findings(rel, field_path, raw_text))
        findings.extend(_patch_type_compatibility_findings(rel, boundary, mesh_patches))
        findings.extend(_alphat_incompatible_patch_type_findings(rel, expanded_text, mesh_patches))
        findings.extend(_patch_value_entry_findings(rel, expanded_text))
        findings.extend(_boundary_condition_semantics_findings(rel, expanded_text))
        findings.extend(_compressible_boundary_condition_gamma_findings(root, rel, expanded_text))
        findings.extend(_compressible_boundary_condition_psi_findings(root, rel, expanded_text))
        findings.extend(_constraint_patch_duplicate_with_include_findings(rel, raw_text, boundary, mesh_patches))
        findings.extend(_cyclic_ami_vector_option_findings(root, rel, expanded_text, boundary))
        findings.extend(_cyclic_acmi_nonoverlap_order_findings(root, rel, expanded_text, boundary))
        findings.extend(_acmi_turbulence_constraint_patch_findings(root, rel, expanded_text, boundary, mesh_patches))
        orphan = _orphan_initial_field_file_finding(root, rel, findings[finding_start:])
        if orphan is not None:
            findings.append(orphan)
    findings.extend(_missing_initial_fields_from_fvsolution_findings(root))
    return findings


ORPHAN_INITIAL_FIELD_FILE_NAMES = {
    "cellToRegion",
}


def _orphan_initial_field_file_finding(
    root: Path,
    rel: str,
    field_findings: list[ValidationFinding],
) -> ValidationFinding | None:
    field_name = Path(rel).name
    if field_name not in ORPHAN_INITIAL_FIELD_FILE_NAMES:
        return None
    fatal_mesh_findings = [
        item
        for item in field_findings
        if item.severity == "fatal"
        and item.type
        in {
            "boundary_field_inconsistent",
            "boundary_patch_type_mismatch",
            "missing_boundary_field",
        }
    ]
    if not fatal_mesh_findings:
        return None
    if _initial_field_name_is_referenced(root, field_name):
        return None
    return ValidationFinding(
        type="orphan_initial_field_file",
        severity="fatal",
        file=rel,
        location="0",
        message=(
            f"{rel} appears to be an inherited auxiliary field with mesh-boundary failures and no "
            "solver/model references; move it aside before repairing required fields"
        ),
        evidence={
            "field_name": field_name,
            "field_paths": [rel],
            "trigger_findings": sorted({item.type for item in fatal_mesh_findings}),
            "recommended_tool": "remove_orphan_initial_field_files",
            "static_confidence": "reference_case_auxiliary_field_orphan_contract",
        },
    )


def _initial_field_name_is_referenced(root: Path, field_name: str) -> bool:
    fv_solution = root / "system" / "fvSolution"
    if fv_solution.is_file():
        solvers = find_named_block(read_text(fv_solution), "solvers")
        if solvers and field_name in _initial_field_names_from_solver_blocks(solvers.body):
            return True
    pattern = re.compile(rf"(?<![A-Za-z0-9_.]){re.escape(field_name)}(?![A-Za-z0-9_.])")
    for base in (root / "system", root / "constant"):
        if not base.is_dir():
            continue
        for path in sorted(item for item in base.rglob("*") if item.is_file()):
            rel = path.relative_to(root).as_posix()
            if rel.startswith("constant/polyMesh/") or rel.endswith(".bak"):
                continue
            if pattern.search(strip_foam_comments(read_text(path))):
                return True
    return False


def _cyclic_acmi_nonoverlap_order_findings(
    root: Path,
    rel: str,
    text: str,
    boundary: dict[str, dict[str, str | None]],
) -> list[ValidationFinding]:
    boundary_block = find_named_block(text, "boundaryField")
    if not boundary_block:
        return []
    field_blocks = [block for block in named_blocks(boundary_block.body)]
    order = {block.name: index for index, block in enumerate(field_blocks)}
    by_name = {block.name: block for block in field_blocks}
    mesh_acmi = _mesh_cyclic_acmi_nonoverlap_patches(root)
    findings: list[ValidationFinding] = []
    for patch_name, non_overlap in mesh_acmi.items():
        field_patch_type = (boundary.get(patch_name) or {}).get("type")
        if field_patch_type != "cyclicACMI":
            continue
        if patch_name not in order or non_overlap not in order:
            continue
        if order[non_overlap] < order[patch_name]:
            continue
        entries = _inline_aware_primitive_entries(by_name[patch_name].body)
        if "value" in entries:
            continue
        findings.append(
            ValidationFinding(
                type="cyclic_acmi_nonoverlap_patch_order_risk",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{patch_name}",
                message=(
                    f"cyclicACMI patch {patch_name} appears before its non-overlap patch "
                    f"{non_overlap} and has no initial value; OpenFOAM can fail during patch construction"
                ),
                evidence={
                    "patch": patch_name,
                    "nonOverlapPatch": non_overlap,
                    "patch_order": order[patch_name],
                    "nonoverlap_order": order[non_overlap],
                    "recommended_tool": "normalize_cyclic_acmi_patch_order",
                },
            )
        )
    return findings


def _mesh_cyclic_acmi_nonoverlap_patches(root: Path) -> dict[str, str]:
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        return {}
    result: dict[str, str] = {}
    for item in parse_boundary_file(read_text(boundary_path)):
        if item.get("type") != "cyclicACMI":
            continue
        name = str(item.get("name") or "")
        non_overlap = str(item.get("nonOverlapPatch") or "")
        if name and non_overlap:
            result[name] = non_overlap
    return result


def _missing_initial_fields_from_fvsolution_findings(root: Path) -> list[ValidationFinding]:
    fv_solution = root / "system" / "fvSolution"
    zero_dir = root / "0"
    if not fv_solution.is_file() or not zero_dir.is_dir():
        return []
    solvers = find_named_block(read_text(fv_solution), "solvers")
    if solvers is None:
        return []
    required = sorted(_initial_field_names_from_solver_blocks(solvers.body))
    missing = [field for field in required if not (zero_dir / field).is_file()]
    if not missing:
        return []
    return [
        ValidationFinding(
            type="missing_initial_field_from_solver_entry",
            severity="fatal",
            file="0",
            location="fvSolution/solvers",
            message=(
                "fvSolution declares solver entries for initial fields that are absent from 0/: "
                + ", ".join(f"0/{field}" for field in missing)
            ),
            evidence={
                "missing_fields": missing,
                "source": "system/fvSolution/solvers",
                "recommended_tools": [
                    "normalize_fvsolution_model_solver_fields",
                    *(
                        ["initialize_bounded_thermo_startup_fields"]
                        if "e" in missing
                        else []
                    ),
                    "find_reference_field_file",
                    "copy_field_file_from_reference",
                    "create_field_file",
                    "reconcile_boundary_fields",
                ],
            },
        )
    ]


def _initial_field_names_from_solver_blocks(body: str) -> set[str]:
    known_fields = {
        "U",
        "p",
        "p_rgh",
        "pd",
        "T",
        "h",
        "e",
        "k",
        "epsilon",
        "omega",
        "nut",
        "nuTilda",
        "R",
        "v2",
        "f",
        "alphat",
    }
    fields: set[str] = set()
    for block in named_blocks(body):
        name = block.name.strip('"')
        for candidate in _solver_family_block_name_candidates(name):
            base = re.sub(r"Final$", "", candidate)
            if base in known_fields or base.startswith("alpha."):
                fields.add(base)
    return fields


def _single_phase_model_initial_field_findings(root: Path) -> list[ValidationFinding]:
    zero_dir = root / "0"
    if not zero_dir.is_dir() or _phase_names(root):
        return []
    required: set[str] = set()
    application = _control_application(root) or ""
    thermo_path = root / "constant" / "thermophysicalProperties"
    thermo_text = read_text(thermo_path) if thermo_path.is_file() else ""
    if application.startswith("rho") and thermo_text:
        required.add("T")
        energy = _thermophysical_energy_variable(thermo_text)
        if energy:
            required.add(energy)

    turbulence_source, turbulence_text = _single_phase_turbulence_source(root)
    if turbulence_text:
        required.update(_required_single_phase_turbulence_fields(turbulence_text, compressible=bool(thermo_text)))

    existing_fields = {path.name for path in zero_dir.iterdir() if path.is_file() and not path.name.endswith(".bak")}
    missing = sorted(field for field in required if field not in existing_fields)
    if not missing:
        return []
    return [
        ValidationFinding(
            type="missing_model_required_initial_fields",
            severity="fatal",
            file="0",
            location=turbulence_source or "constant/thermophysicalProperties",
            message=(
                "case model dictionaries may require initial fields that are absent from 0/: "
                + ", ".join(f"0/{field}" for field in missing)
            ),
            evidence={
                "missing_fields": missing,
                "source": turbulence_source or "constant/thermophysicalProperties",
                "required_by": "thermophysical_or_turbulence_model",
                "static_confidence": "openfoam_must_read_contract",
                "recommended_tools": [
                    *(
                        ["initialize_bounded_thermo_startup_fields"]
                        if "e" in missing
                        else []
                    ),
                    "find_reference_field_file",
                    "copy_field_file_from_reference",
                    "create_field_file",
                    "reconcile_boundary_fields",
                    "reconcile_case_field_dimensions",
                ],
                "do_not_invent_physical_values": True,
            },
        )
    ]


def _turbulence_dictionary_consistency_findings(root: Path) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    source_file, turbulence_text = _single_phase_turbulence_source(root)
    if source_file and turbulence_text:
        findings.extend(_turbulence_text_consistency_findings(source_file, turbulence_text))
    for phase in _phase_names(root):
        phase_source, phase_text = _phase_turbulence_source(root, phase)
        if phase_source and phase_text:
            findings.extend(_turbulence_text_consistency_findings(phase_source, phase_text, phase=phase))
    return findings


def _turbulence_text_consistency_findings(
    source_file: str,
    text: str,
    *,
    phase: str | None = None,
) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(text)
    simulation_type = primitive_entry(cleaned, "simulationType")
    if simulation_type in {None, "", "laminar"}:
        return []
    if simulation_type not in {"RAS", "LES"}:
        return [
            ValidationFinding(
                type="turbulence_model_contract_inconsistent",
                severity="fatal",
                file=source_file,
                location="simulationType",
                message=(
                    f"{source_file} has unsupported simulationType {simulation_type!r}; "
                    "expected laminar, RAS, or LES"
                ),
                evidence={
                    "phase": phase,
                    "simulationType": simulation_type,
                    "valid_simulation_types": ["laminar", "RAS", "LES"],
                    "required_by": "OpenFOAM turbulence model selection",
                },
            )
        ]

    active_block = find_named_block(cleaned, simulation_type)
    active_model_key = f"{simulation_type}Model"
    active_model = _turbulence_model_name(cleaned, simulation_type)
    top_level_active_model = primitive_entry(cleaned, active_model_key)

    inactive_type = "LES" if simulation_type == "RAS" else "RAS"
    inactive_model_key = f"{inactive_type}Model"
    inactive_block = find_named_block(cleaned, inactive_type)
    inactive_model = _turbulence_model_name(cleaned, inactive_type)
    if not inactive_model:
        inactive_model = primitive_entry(cleaned, inactive_model_key)

    findings: list[ValidationFinding] = []
    normalized_active_model = _normalized_turbulence_model_token(active_model)
    if active_model and normalized_active_model and normalized_active_model != active_model:
        findings.append(
            ValidationFinding(
                type="turbulence_model_name_alias",
                severity="fatal",
                file=source_file,
                location=f"{simulation_type}/{active_model_key}",
                message=(
                    f"{source_file} uses turbulence model name {active_model!r}; "
                    f"OpenFOAM expects the model word {normalized_active_model!r}"
                ),
                evidence={
                    "phase": phase,
                    "simulationType": simulation_type,
                    "current_model": active_model,
                    "expected_model": normalized_active_model,
                    "recommended_tool": "normalize_turbulence_model_names",
                },
            )
        )
    if not active_block:
        evidence: dict[str, object] = {
            "phase": phase,
            "simulationType": simulation_type,
            "missing_block": simulation_type,
            "required_model_key": active_model_key,
            "required_by": "OpenFOAM turbulence model selection",
            "recommended_tools": ["patch_dictionary_block", "write_openfoam_file"],
        }
        if top_level_active_model:
            evidence["top_level_model_key"] = active_model_key
            evidence["top_level_model"] = top_level_active_model
            evidence["reason"] = (
                f"OpenFOAM reads {active_model_key} from the {simulation_type} sub-dictionary, "
                "not from a top-level primitive entry"
            )
        findings.append(
            ValidationFinding(
                type="turbulence_model_contract_inconsistent",
                severity="fatal",
                file=source_file,
                location=simulation_type,
                message=(
                    f"{source_file} sets simulationType {simulation_type}, but no active "
                    f"{simulation_type} sub-dictionary is present"
                ),
                evidence=evidence,
            )
        )
        active_model = None

    if not active_model:
        evidence: dict[str, object] = {
            "phase": phase,
            "simulationType": simulation_type,
            "missing_model_key": f"{active_model_key} or model",
            "required_by": "OpenFOAM turbulence model selection",
            "recommended_tools": ["write_openfoam_file"],
        }
        if inactive_model:
            evidence["inactive_model_key"] = inactive_model_key
            evidence["inactive_model"] = inactive_model
        findings.append(
            ValidationFinding(
                type="turbulence_model_contract_inconsistent",
                severity="fatal",
                file=source_file,
                location=active_model_key,
                message=(
                    f"{source_file} sets simulationType {simulation_type}, but no active "
                    f"{active_model_key} entry is present"
                ),
                evidence=evidence,
            )
        )

    if inactive_model and not active_model:
        findings.append(
            ValidationFinding(
                type="turbulence_model_contract_inconsistent",
                severity="fatal",
                file=source_file,
                location=inactive_model_key,
                message=(
                    f"{source_file} sets simulationType {simulation_type}, but only the inactive "
                    f"{inactive_model_key} entry is populated"
                ),
                evidence={
                    "phase": phase,
                    "simulationType": simulation_type,
                    "inactive_model_key": inactive_model_key,
                    "inactive_model": inactive_model,
                    "required_active_model_key": active_model_key,
                    "required_by": "OpenFOAM turbulence model selection",
                    "recommended_tools": ["write_openfoam_file"],
                },
            )
        )
    if simulation_type == "LES" and active_block:
        les_model = str(active_model or "").strip()
        if les_model.lower() == "smagorinsky" and les_model != "Smagorinsky":
            findings.append(
                ValidationFinding(
                    type="turbulence_model_contract_inconsistent",
                    severity="fatal",
                    file=source_file,
                    location="LES/LESModel",
                    message=(
                        f"{source_file} uses LESModel {les_model!r}; OpenFOAM v2406 expects "
                        "the Smagorinsky model type to be capitalized"
                    ),
                    evidence={
                        "phase": phase,
                        "simulationType": simulation_type,
                        "model_key": active_model_key,
                        "current_model": les_model,
                        "suggested_model": "Smagorinsky",
                        "recommended_tools": ["patch_dictionary_block", "patch_dictionary_entry"],
                    },
                )
            )
        if primitive_entry(active_block.body, "delta") is None:
            findings.append(
                ValidationFinding(
                    type="turbulence_model_contract_inconsistent",
                    severity="fatal",
                    file=source_file,
                    location="LES/delta",
                    message=(
                        f"{source_file} sets simulationType LES, but the LES sub-dictionary "
                        "does not declare a delta model"
                    ),
                    evidence={
                        "phase": phase,
                        "simulationType": simulation_type,
                        "missing_entry": "delta",
                        "required_by": "OpenFOAM LES delta selection",
                        "suggested_delta": "cubeRootVol",
                        "recommended_tools": ["patch_dictionary_block", "patch_dictionary_entry"],
                    },
                )
            )
    return findings


def _thermophysical_energy_variable(text: str) -> str | None:
    thermo = find_named_block(text, "thermoType")
    energy = primitive_entry(thermo.body, "energy") if thermo else primitive_entry(text, "energy")
    if energy == "sensibleInternalEnergy":
        return "e"
    if energy == "sensibleEnthalpy":
        return "h"
    return None


def _single_phase_turbulence_source(root: Path) -> tuple[str | None, str | None]:
    for rel in ("constant/turbulenceProperties", "constant/momentumTransport"):
        path = root / rel
        if path.is_file():
            return rel, read_text(path)
    return None, None


def _turbulence_model_name(cleaned_text: str, simulation_type: str) -> str | None:
    model_key = f"{simulation_type}Model"
    model_block = find_named_block(cleaned_text, simulation_type)
    if model_block:
        return primitive_entry(model_block.body, model_key) or primitive_entry(model_block.body, "model")
    return primitive_entry(cleaned_text, model_key)


def _normalized_turbulence_model_token(value: str | None) -> str | None:
    if not value:
        return None
    compact = re.sub(r"[^A-Za-z0-9]+", "", value).lower()
    aliases = {
        "standardkepsilon": "kEpsilon",
        "kepsilon": "kEpsilon",
        "kespilon": "kEpsilon",
        "rngkepsilon": "RNGkEpsilon",
        "realizablekepsilon": "realizableKE",
        "realizableke": "realizableKE",
        "komegasst": "kOmegaSST",
        "komega": "kOmega",
        "spalartallmaras": "SpalartAllmaras",
        "spalartallmarasdns": "SpalartAllmaras",
        "smagorinsky": "Smagorinsky",
    }
    return aliases.get(compact)


def _required_single_phase_turbulence_fields(text: str, *, compressible: bool) -> set[str]:
    cleaned = strip_foam_comments(text)
    simulation_type = primitive_entry(cleaned, "simulationType")
    if simulation_type not in {"RAS", "LES"}:
        return set()
    if re.search(r"(?m)^\s*turbulence\s+off\s*;", cleaned):
        return set()
    model = _turbulence_model_name(cleaned, simulation_type)
    required = {"nut"}
    contract = rans_model_contract(model) if simulation_type == "RAS" else None
    if contract:
        required.update(contract.required_fields)
    elif simulation_type == "LES":
        model_lc = str(model or "").lower()
        if "keqn" in model_lc:
            required.add("k")
    elif simulation_type == "RAS":
        required.update({"k", "epsilon"})
    if compressible:
        required.add("alphat")
    return required


def _phase_turbulence_initial_field_findings(root: Path) -> list[ValidationFinding]:
    phases = _phase_names(root)
    zero_dir = root / "0"
    if not phases or not zero_dir.is_dir():
        return []

    phase_properties = read_text(root / "constant" / "phaseProperties") if (root / "constant" / "phaseProperties").is_file() else ""
    existing_fields = {path.name for path in zero_dir.iterdir() if path.is_file()}
    findings: list[ValidationFinding] = []
    for phase in phases:
        source_file, turbulence_text = _phase_turbulence_source(root, phase)
        if source_file is None or turbulence_text is None:
            continue
        required = _required_phase_turbulence_fields(turbulence_text, phase_properties, existing_fields, phase)
        missing = [field for field in required if field not in existing_fields]
        if not missing:
            continue
        suggested_files = [
            suggestion
            for field in missing
            if (suggestion := _suggest_phase_sibling_field_file(root, existing_fields, field)) is not None
        ]
        findings.append(
            ValidationFinding(
                type="missing_phase_turbulence_initial_fields",
                severity="fatal",
                file="0",
                location=source_file,
                message=(
                    f"{source_file} enables phase turbulence for {phase}, but required initial fields are absent: "
                    + ", ".join(f"0/{field}" for field in missing)
                ),
                evidence={
                    "phase": phase,
                    "missing_fields": missing,
                    "source": source_file,
                    "required_by": "phase_turbulence_model",
                    "recommended_tools": [
                        "write_openfoam_file",
                        "find_reference_field_file",
                        "copy_field_file_from_reference",
                        "create_field_file",
                        "reconcile_boundary_fields",
                    ],
                    "suggested_field_files": suggested_files,
                    "safe_template_hint": (
                        "Prefer a matching reference field. If unavailable, use an existing same-family phase field "
                        "as the boundary template and replace only the FoamFile object name."
                    ),
                },
            )
        )
    return findings


def _turbulence_initial_value_findings(root: Path) -> list[ValidationFinding]:
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return []

    findings: list[ValidationFinding] = []
    source_file, turbulence_text = _single_phase_turbulence_source(root)
    if source_file and turbulence_text and not _phase_names(root):
        findings.extend(
            _nonpositive_turbulence_denominator_findings(
                root,
                source_file=source_file,
                turbulence_text=turbulence_text,
                field_suffix="",
                phase=None,
            )
        )
    for phase in _phase_names(root):
        phase_source, phase_text = _phase_turbulence_source(root, phase)
        if phase_source and phase_text:
            findings.extend(
                _nonpositive_turbulence_denominator_findings(
                    root,
                    source_file=phase_source,
                    turbulence_text=phase_text,
                    field_suffix=f".{phase}",
                    phase=phase,
                )
            )
    return findings


def _nonpositive_turbulence_denominator_findings(
    root: Path,
    *,
    source_file: str,
    turbulence_text: str,
    field_suffix: str,
    phase: str | None,
) -> list[ValidationFinding]:
    cleaned = strip_foam_comments(turbulence_text)
    simulation_type = primitive_entry(cleaned, "simulationType")
    if simulation_type != "RAS":
        return []
    if re.search(r"(?m)^\s*turbulence\s+off\s*;", cleaned):
        return []
    model = _turbulence_model_name(cleaned, "RAS")
    contract = rans_model_contract(model)
    if contract:
        denominator_fields = sorted(contract.denominator_fields)
    else:
        denominator_fields = ["epsilon"]
    if not denominator_fields:
        return []

    findings: list[ValidationFinding] = []
    for base_field in denominator_fields:
        field_name = f"{base_field}{field_suffix}"
        field_path = root / "0" / field_name
        if not field_path.is_file():
            continue
        value = uniform_scalar_internal_field(read_text(field_path))
        if value is None or value > 0:
            continue
        rel = field_path.relative_to(root).as_posix()
        findings.append(
            ValidationFinding(
                type="turbulence_initial_field_nonpositive",
                severity="fatal",
                file=rel,
                location="internalField",
                message=(
                    f"{source_file} selects RAS model {model or '<unknown>'}, but {rel} has "
                    f"non-positive uniform internalField {value:g}; OpenFOAM turbulence models "
                    "can divide by this field during initialization"
                ),
                evidence={
                    "phase": phase,
                    "source": source_file,
                    "simulationType": simulation_type,
                    "RASModel": model,
                    "field": field_name,
                    "internalField": value,
                    "required_by": "OpenFOAM RAS turbulence model initialization",
                    "static_confidence": "openfoam_runtime_division_contract",
                    "recommended_tool": "normalize_turbulence_positive_initial_fields",
                    "recommended_tools": [
                        "normalize_turbulence_positive_initial_fields",
                        "find_reference_field_file",
                        "copy_field_file_from_reference",
                    ],
                    "safe_repair_hint": (
                        "Prefer a reference- or physics-derived positive turbulence value. "
                        "For smoke testing only, use a small positive floor instead of zero."
                    ),
                },
            )
        )
    return findings


def _phase_names(root: Path) -> list[str]:
    path = root / "constant" / "phaseProperties"
    if not path.is_file():
        return []
    phases = primitive_entry(read_text(path), "phases")
    if not phases:
        return []
    return re.findall(r"[A-Za-z_][\w.-]*", phases)


def _phase_turbulence_source(root: Path, phase: str) -> tuple[str | None, str | None]:
    for base in ("turbulenceProperties", "momentumTransport"):
        rel = f"constant/{base}.{phase}"
        path = root / rel
        if path.is_file():
            return rel, read_text(path)
    return None, None


def _required_phase_turbulence_fields(
    turbulence_text: str,
    phase_properties: str,
    existing_fields: set[str],
    phase: str,
) -> list[str]:
    cleaned = strip_foam_comments(turbulence_text)
    simulation_type = primitive_entry(cleaned, "simulationType")
    if simulation_type not in {"RAS", "LES"}:
        return []
    if re.search(r"(?m)^\s*turbulence\s+off\s*;", cleaned):
        return []

    model = _turbulence_model_name(cleaned, simulation_type)
    required = {f"nut.{phase}"}
    contract = rans_model_contract(model) if simulation_type == "RAS" else None
    if contract:
        required.update(f"{field}.{phase}" for field in contract.required_fields)
    elif simulation_type == "LES":
        model_lc = str(model or "").lower()
        if "keqn" in model_lc:
            required.add(f"k.{phase}")
    elif simulation_type == "RAS":
        required.update({f"k.{phase}", f"epsilon.{phase}"})
    if _phase_energy_transport_implies_alphat(phase_properties, existing_fields, phase):
        required.add(f"alphat.{phase}")
    return sorted(required)


def _phase_energy_transport_implies_alphat(phase_properties: str, existing_fields: set[str], phase: str) -> bool:
    if f"alphat.{phase}" in existing_fields:
        return True
    if any(field.startswith("alphat.") for field in existing_fields):
        return True
    if f"T.{phase}" in existing_fields:
        return True
    return "heatTransfer" in strip_foam_comments(phase_properties)


def _suggest_phase_sibling_field_file(
    root: Path,
    existing_fields: set[str],
    target_field: str,
) -> dict[str, str] | None:
    if "." not in target_field:
        return None
    base, _phase = target_field.split(".", 1)
    sibling_fields = sorted(field for field in existing_fields if field.startswith(f"{base}.") and field != target_field)
    if len(sibling_fields) != 1:
        return None
    template_field = sibling_fields[0]
    template_path = root / "0" / template_field
    if not template_path.is_file():
        return None
    content = _retarget_phase_field_content(read_text(template_path), template_field, target_field)
    return {
        "target_relative_path": f"0/{target_field}",
        "template_relative_path": f"0/{template_field}",
        "content": content,
    }


def _retarget_phase_field_content(text: str, template_field: str, target_field: str) -> str:
    if "." in template_field and "." in target_field:
        old_phase = template_field.split(".", 1)[1]
        new_phase = target_field.split(".", 1)[1]
        text = re.sub(
            rf"(?<![\w.-])([A-Za-z_][\w]*)\.{re.escape(old_phase)}(?![\w.-])",
            rf"\g<1>.{new_phase}",
            text,
        )
    return re.sub(
        r"(?m)^(\s*object\s+)[^;]+;",
        rf"\g<1>{target_field};",
        text,
        count=1,
    )


def _solver_family_block_name_candidates(name: str) -> set[str]:
    if not name or "$" in name:
        return set()
    if "|" in name and "(" in name and ")" in name:
        inner_match = re.search(r"\(([^()]+)\)", name)
        if not inner_match:
            return set()
        suffix = name[inner_match.end() :]
        return {
            item + suffix
            for item in inner_match.group(1).split("|")
            if re.match(r"^[A-Za-z_][\w.]*$", item)
        }
    if re.match(r"^[A-Za-z_][\w.]*$", name):
        return {name}
    return set()


def _anonymous_nested_patch_body_findings(rel: str, text: str) -> list[ValidationFinding]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        body = strip_foam_comments(block.body).lstrip()
        if not body.startswith("{"):
            continue
        findings.append(
            ValidationFinding(
                type="boundary_field_anonymous_nested_patch_body",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{block.name}",
                message=(
                    f"field boundary patch {block.name} starts with an anonymous nested dictionary; "
                    "OpenFOAM expects primitive entries directly in the patch block"
                ),
                evidence={
                    "patch": block.name,
                    "inner_body": _strip_single_anonymous_outer_block(block.body),
                    "recommended_tool": "normalize_boundary_field_nested_patch_bodies",
                },
            )
        )
    return findings


def _strip_single_anonymous_outer_block(body: str) -> str:
    candidate = strip_foam_comments(body).strip()
    if not candidate.startswith("{") or not candidate.endswith("}"):
        return body.strip()
    depth = 0
    for index, char in enumerate(candidate):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                if index == len(candidate) - 1:
                    return candidate[1:index].strip()
                return body.strip()
    return body.strip()


def _duplicate_include_patch_findings(rel: str, field_path: Path, raw_text: str) -> list[ValidationFinding]:
    boundary = find_named_block(raw_text, "boundaryField")
    if not boundary:
        return []
    explicit_patches = {
        block.name
        for block in named_blocks(boundary.body)
        if block.name not in {"FoamFile", "boundaryField"}
    }
    include_sources = field_local_include_patch_sources(field_path, raw_text)
    duplicates = sorted(patch for patch in explicit_patches if patch in include_sources)
    return [
        ValidationFinding(
            type="boundary_patch_duplicate_with_include",
            severity="fatal",
            file=rel,
            location=f"boundaryField/{patch}",
            message=f"field explicitly defines patch {patch}, but a field-local include already defines it",
            evidence={
                "patch": patch,
                "include_sources": include_sources.get(patch, []),
                "recommended_tool": "remove_boundary_patch_block",
            },
        )
        for patch in duplicates
    ]


def _patch_type_compatibility_findings(
    rel: str,
    boundary: dict[str, dict[str, str | None]],
    mesh_patches: dict[str, str | None],
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for mesh_patch, mesh_type in mesh_patches.items():
        entry_name, entry = _matching_boundary_entry(mesh_patch, boundary)
        if not entry:
            continue
        field_type = entry.get("type")
        if _is_wall_function_patch_type(field_type) and mesh_type != "wall":
            findings.append(
                ValidationFinding(
                    type="wall_function_on_nonwall_patch",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{entry_name}",
                    message=(
                        f"field patch {entry_name} uses wall-function type {field_type}, but mesh patch "
                        f"{mesh_patch} has type {mesh_type}; OpenFOAM requires wall functions only on wall patches"
                    ),
                    evidence={
                        "mesh_patch": mesh_patch,
                        "mesh_patch_type": mesh_type,
                        "field_patch_entry": entry_name,
                        "field_patch_type": field_type,
                        "required_mesh_patch_type": "wall",
                        "required_by": "OpenFOAM wall-function patch contract",
                        "static_confidence": "openfoam_must_read_contract",
                        "recommended_tool": "normalize_nonwall_wall_function_patch_types",
                    },
                )
            )
            continue
        expected = required_field_patch_type(mesh_type)
        if expected and field_type == expected:
            continue
        if expected is None and field_patch_type_allowed_for_mesh(field_type, mesh_type):
            continue
        findings.append(
            ValidationFinding(
                type="boundary_patch_type_mismatch",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{entry_name}",
                message=(
                    f"mesh patch {mesh_patch} has type {mesh_type}, but field patch "
                    f"{entry_name} uses type {field_type}; expected {expected}"
                ),
                evidence={
                    "mesh_patch": mesh_patch,
                    "mesh_patch_type": mesh_type,
                    "field_patch_entry": entry_name,
                    "field_patch_type": field_type,
                    "expected_field_patch_type": expected or "non_constraint_patch_type",
                    "recommended_tool": "normalize_nonwall_wall_function_patch_types"
                    if str(field_type or "").endswith("WallFunction") and mesh_type != "wall"
                    else "patch_boundary_field",
                },
            )
        )
    return findings


ALPHAT_FIELD_INCOMPATIBLE_PATCH_TYPES = {
    "freestreamPressure",
    "freestreamVelocity",
}


def _alphat_incompatible_patch_type_findings(
    rel: str,
    text: str,
    mesh_patches: dict[str, str | None],
) -> list[ValidationFinding]:
    field_name = Path(rel).name
    if not (field_name == "alphat" or field_name.startswith("alphat.")):
        return []
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    findings: list[ValidationFinding] = []
    for block in named_blocks(boundary.body):
        entries = _inline_aware_primitive_entries(block.body)
        patch_type = entries.get("type")
        mesh_type = mesh_patches.get(block.name)
        if patch_type not in ALPHAT_FIELD_INCOMPATIBLE_PATCH_TYPES:
            continue
        if is_constraint_patch_type(mesh_type):
            continue
        findings.append(
            ValidationFinding(
                type="alphat_incompatible_patch_type",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{block.name}",
                message=(
                    f"{rel} patch {block.name} uses {patch_type}, which is a flow/pressure patchField and "
                    "not valid for the scalar alphat field"
                ),
                evidence={
                    "patch": block.name,
                    "patch_type": patch_type,
                    "mesh_patch_type": mesh_type,
                    "replacement_patch_type": "calculated",
                    "recommended_tool": "normalize_compressible_alphat_wall_functions",
                    "static_confidence": "OpenFOAM_field_specific_patchField_contract",
                },
            )
        )
    return findings


def _compressible_alphat_wall_function_findings(root: Path) -> list[ValidationFinding]:
    if not _case_has_thermophysical_model(root):
        return []
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return []
    findings: list[ValidationFinding] = []
    for path in sorted(zero_dir.iterdir()):
        if (
            not path.is_file()
            or path.name.endswith(".bak")
            or not (path.name == "alphat" or path.name.startswith("alphat."))
        ):
            continue
        rel = path.relative_to(root).as_posix()
        text = read_text(path)
        boundary = find_named_block(text, "boundaryField")
        if not boundary:
            continue
        for block in named_blocks(boundary.body):
            entries = _inline_aware_primitive_entries(block.body)
            if entries.get("type") != "alphatWallFunction":
                continue
            findings.append(
                ValidationFinding(
                    type="compressible_alphat_wall_function_namespace_missing",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{block.name}",
                    message=(
                        f"{rel} patch {block.name} uses alphatWallFunction in a thermophysical case; "
                        "OpenFOAM 2406 expects compressible::alphatWallFunction"
                    ),
                    evidence={
                        "patch": block.name,
                        "current_patch_type": "alphatWallFunction",
                        "expected_patch_type": "compressible::alphatWallFunction",
                        "recommended_tool": "normalize_compressible_alphat_wall_functions",
                        "static_confidence": "OpenFOAM_compressible_alphat_patch_contract",
                    },
                )
            )
    return findings


def _case_has_thermophysical_model(root: Path) -> bool:
    constant = root / "constant"
    if not constant.is_dir():
        return False
    return any(path.is_file() and path.name.startswith("thermophysicalProperties") for path in constant.iterdir())


def _is_wall_function_patch_type(field_patch_type: str | None) -> bool:
    value = str(field_patch_type or "")
    bare = value.rsplit("::", 1)[-1]
    return bare.endswith("WallFunction")


def _constraint_patch_duplicate_with_include_findings(
    rel: str,
    raw_text: str,
    boundary: dict[str, dict[str, str | None]],
    mesh_patches: dict[str, str | None],
) -> list[ValidationFinding]:
    if not field_uses_set_constraint_types(raw_text):
        return []
    findings: list[ValidationFinding] = []
    for mesh_patch, mesh_type in mesh_patches.items():
        if not is_constraint_patch_type(mesh_type):
            continue
        entry_name, entry = _matching_boundary_entry(mesh_patch, boundary)
        if not entry:
            continue
        field_type = entry.get("type")
        if field_type != mesh_type:
            continue
        findings.append(
            ValidationFinding(
                type="boundary_constraint_patch_duplicate_with_include",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{entry_name}",
                message=(
                    f"field explicitly defines constraint patch {entry_name} while "
                    "setConstraintTypes is included; remove the explicit block and let "
                    "OpenFOAM provide the constraint patchField"
                ),
                evidence={
                    "mesh_patch": mesh_patch,
                    "mesh_patch_type": mesh_type,
                    "field_patch_entry": entry_name,
                    "field_patch_type": field_type,
                    "include": "caseDicts/setConstraintTypes",
                    "recommended_tool": "remove_boundary_patch_block",
                },
            )
        )
    return findings


def _acmi_turbulence_constraint_patch_findings(
    root: Path,
    rel: str,
    text: str,
    boundary: dict[str, dict[str, str | None]],
    mesh_patches: dict[str, str | None],
) -> list[ValidationFinding]:
    if Path(rel).name not in {"nut", "k", "epsilon", "omega", "nuTilda", "R", "v2", "f"}:
        return []
    if not any(mesh_type == "cyclicACMI" for mesh_type in mesh_patches.values()):
        return []
    findings: list[ValidationFinding] = []
    for mesh_patch, mesh_type in mesh_patches.items():
        if not is_constraint_patch_type(mesh_type):
            continue
        entry_name, entry = _matching_boundary_entry(mesh_patch, boundary)
        if not entry:
            continue
        if entry.get("type") != mesh_type:
            continue
        findings.append(
            ValidationFinding(
                type="acmi_turbulence_constraint_patch_explicit",
                severity="fatal",
                file=rel,
                location=f"boundaryField/{entry_name}",
                message=(
                    f"{rel} explicitly defines ACMI/constraint patch {entry_name}; "
                    "RAS turbulence fields should let caseDicts/setConstraintTypes provide constraint patchFields"
                ),
                evidence={
                    "mesh_patch": mesh_patch,
                    "mesh_patch_type": mesh_type,
                    "field_patch_entry": entry_name,
                    "field_patch_type": entry.get("type"),
                    "recommended_tool": "normalize_acmi_turbulence_constraint_patches",
                    "static_confidence": "dynamic_ACMI_RAS_constraint_patch_contract",
                },
            )
        )
    return findings


def _matching_boundary_entry(
    patch_name: str,
    boundary: dict[str, dict[str, str | None]],
) -> tuple[str | None, dict[str, str | None] | None]:
    for entry_name, entry in boundary.items():
        if _patch_name_matches(entry_name, patch_name):
            return entry_name, entry
    return None, None


def _cyclic_ami_vector_option_findings(
    root: Path,
    rel: str,
    text: str,
    boundary: dict[str, dict[str, str | None]],
) -> list[ValidationFinding]:
    foam_file = find_named_block(text, "FoamFile")
    foam_class = primitive_entry(foam_file.body, "class") if foam_file else None
    if foam_class != "volVectorField":
        return []
    boundary_block = find_named_block(text, "boundaryField")
    if not boundary_block:
        return []
    findings: list[ValidationFinding] = []
    for patch_name, patch_info in boundary.items():
        if patch_info.get("type") != "cyclicAMI":
            continue
        patch_block = find_named_block(boundary_block.body, patch_name)
        if not patch_block:
            continue
        use_implicit = primitive_entry(patch_block.body, "useImplicit")
        if str(use_implicit).lower() == "true":
            findings.append(
                ValidationFinding(
                    type="cyclic_ami_vector_use_implicit",
                    severity="fatal",
                    file=rel,
                    location=f"boundaryField/{patch_name}/useImplicit",
                    message="volVectorField cyclicAMI patch has useImplicit true, which can trigger OpenFOAM vector implicit-option failures",
                    evidence={
                        "field_class": foam_class,
                        "patch": patch_name,
                        "patch_type": "cyclicAMI",
                        "entry": "useImplicit",
                        "value": "true",
                    },
                )
            )
    return findings


def _is_patch_covered(patch_name: str, boundary: dict[str, dict[str, str | None]]) -> bool:
    return any(_patch_name_matches(entry_name, patch_name) for entry_name in boundary)


def _boundary_entry_matches_mesh_patch(entry_name: str, mesh_patch_names: set[str]) -> bool:
    return any(_patch_name_matches(entry_name, patch_name) for patch_name in mesh_patch_names)


def _patch_name_matches(entry_name: str, patch_name: str) -> bool:
    if entry_name == patch_name:
        return True
    if entry_name == "defaultFaces" and patch_name in {"frontAndBack", "frontAndBackPlanes"}:
        return True
    if _looks_like_patch_regex(entry_name):
        try:
            return re.fullmatch(entry_name, patch_name) is not None
        except re.error:
            return False
    return False


def _looks_like_patch_regex(value: str) -> bool:
    return any(char in value for char in ("(", ")", "|", "*", "+", "?", "[", "]", "^", "$"))
