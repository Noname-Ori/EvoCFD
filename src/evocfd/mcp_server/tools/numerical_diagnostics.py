from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path
from .field_includes import expand_field_local_includes, field_local_include_dependencies
from .foam_dict import find_named_block, named_blocks, parse_boundary_file, primitive_entries, primitive_entry, strip_foam_comments


IMPORTANT_FIELD_ENTRIES = ("type", "value", "inletValue", "freestreamValue", "uniformValue")
FVSCHEMES_BLOCKS = (
    "ddtSchemes",
    "gradSchemes",
    "divSchemes",
    "laplacianSchemes",
    "interpolationSchemes",
    "snGradSchemes",
)
NUMBER_RE = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def inspect_initial_fields(
    case_path: str | Path,
    *,
    fields: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "inspect_initial_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        zero_dir = root / "0"
        if not zero_dir.is_dir():
            raise ToolError("0 directory is missing")
        requested = set(fields or [])
        field_paths = [
            path
            for path in sorted(zero_dir.iterdir())
            if path.is_file() and not path.name.endswith(".bak") and (not requested or path.name in requested)
        ]
        inspected = {}
        for path in field_paths:
            raw_text = read_text(path)
            text = expand_field_local_includes(path, raw_text)
            boundary = find_named_block(text, "boundaryField")
            patch_entries = {}
            if boundary:
                for block in named_blocks(boundary.body):
                    entries = _important_field_entries(block.body)
                    patch_entry = {
                        key: entries[key]
                        for key in IMPORTANT_FIELD_ENTRIES
                        if key in entries
                    }
                    for key in IMPORTANT_FIELD_ENTRIES:
                        if key in patch_entry:
                            parsed = _parse_uniform_value(str(patch_entry[key]))
                            if parsed is not None:
                                patch_entry[f"{key}_parsed"] = parsed
                    patch_entries[block.name] = patch_entry
            internal_field = primitive_entry(text, "internalField")
            inspected[path.name] = {
                "relative_path": path.relative_to(root).as_posix(),
                "include_dependencies": field_local_include_dependencies(path, raw_text),
                "dimensions": primitive_entry(text, "dimensions"),
                "internalField": internal_field,
                "internalField_parsed": _parse_uniform_value(internal_field),
                "foam_class": primitive_entry(find_named_block(text, "FoamFile").body, "class")
                if find_named_block(text, "FoamFile")
                else None,
                "boundary_patch_count": len(patch_entries),
                "boundaryField": patch_entries,
            }
        missing = sorted(requested - set(inspected))
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "fields": inspected,
                "missing_requested_fields": missing,
            },
            diagnostics=[
                {
                    "type": "requested_field_missing",
                    "field": field,
                    "message": f"requested initial field is missing: 0/{field}",
                }
                for field in missing
            ],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def inspect_numerical_settings(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "inspect_numerical_settings"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        artifacts = {
            "case_path": str(root),
            "controlDict": _control_dict_summary(root / "system" / "controlDict"),
            "fvSchemes": _fv_schemes_summary(root / "system" / "fvSchemes"),
            "fvSolution": _fv_solution_summary(root / "system" / "fvSolution"),
        }
        return MCPResult(action_id=action_id, tool_name=tool_name, status="success", artifacts=artifacts)
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def inspect_boundary_condition_health(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "inspect_boundary_condition_health"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("case file does not exist: constant/polyMesh/boundary")
        mesh_patches = parse_boundary_file(read_text(boundary_path))
        fields = inspect_initial_fields(root)
        if fields.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=fields.diagnostics,
            )
        role_by_patch = {
            str(patch["name"]): _infer_patch_role(str(patch["name"]), str(patch.get("type") or ""))
            for patch in mesh_patches
        }
        field_map = fields.artifacts.get("fields", {}) if isinstance(fields.artifacts, dict) else {}
        risks: list[dict[str, object]] = []
        patch_reports = {}
        for patch_name, role in role_by_patch.items():
            report = {"role": role, "mesh_type": _mesh_type(mesh_patches, patch_name), "fields": {}}
            for field_name, field_info in field_map.items():
                boundary = field_info.get("boundaryField", {}) if isinstance(field_info, dict) else {}
                entry = boundary.get(patch_name) if isinstance(boundary, dict) else None
                if not isinstance(entry, dict):
                    continue
                report["fields"][field_name] = entry
                risks.extend(_boundary_entry_risks(patch_name, role, str(field_name), entry))
                risks.extend(_field_scale_risks(patch_name, role, str(field_name), field_info, entry))
            patch_reports[patch_name] = report
        risks.extend(_global_field_scale_risks(role_by_patch, field_map))
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "patch_roles": role_by_patch,
                "patch_reports": patch_reports,
                "risk_count": len(risks),
                "risks": risks,
            },
            diagnostics=[
                {
                    "type": "boundary_condition_health_risk",
                    "message": str(risk.get("message")),
                    "risk_type": risk.get("type"),
                    "patch": risk.get("patch"),
                    "field": risk.get("field"),
                }
                for risk in risks
            ],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def summarize_residual_instability(
    log_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "summarize_residual_instability"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        path = Path(log_path).expanduser().resolve()
        if not path.is_file():
            raise ToolError(f"log file does not exist: {path}")
        text = read_text(path)
        equation_records = _solver_records(text)
        continuity_records = _continuity_records(text)
        bounding_records = _bounding_records(text)
        pressure_control_records = _pressure_control_records(text)
        courant_records = _courant_records(text)
        fpe_time = _last_time_before(text, "Foam::sigFpe::sigHandler")
        current_time = _last_solver_time(text)
        indicators = _instability_indicators(
            equation_records,
            continuity_records,
            bounding_records,
            pressure_control_records,
            courant_records,
            text,
        )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "log_path": str(path),
                "last_time": current_time,
                "fpe_time": fpe_time,
                "equation_records": equation_records[-40:],
                "continuity_records": continuity_records[-40:],
                "bounding_records": bounding_records[-40:],
                "pressure_control_records": pressure_control_records[-40:],
                "courant_records": courant_records[-40:],
                "instability_indicators": indicators,
                "repair_hypotheses": _repair_hypotheses(indicators),
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _control_dict_summary(path: Path) -> dict[str, str | None]:
    if not path.is_file():
        return {"missing": "true"}
    text = strip_foam_comments(read_text(path))
    return {
        key: primitive_entry(text, key)
        for key in ("application", "startTime", "endTime", "deltaT", "writeControl", "writeInterval")
    }


def _fv_schemes_summary(path: Path) -> dict[str, dict[str, str] | str]:
    if not path.is_file():
        return {"missing": "true"}
    text = read_text(path)
    summary: dict[str, dict[str, str] | str] = {}
    for block_name in FVSCHEMES_BLOCKS:
        block = find_named_block(text, block_name)
        summary[block_name] = primitive_entries(block.body) if block else {}
    return summary


def _fv_solution_summary(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {"missing": "true"}
    text = strip_foam_comments(read_text(path))
    solvers_block = find_named_block(text, "solvers")
    solvers = {}
    if solvers_block:
        for block in named_blocks(solvers_block.body):
            solvers[block.name] = primitive_entries(block.body)
    summary: dict[str, object] = {"solvers": solvers}
    for algorithm in ("SIMPLE", "PIMPLE", "PISO"):
        block = find_named_block(text, algorithm)
        if block:
            entries = primitive_entries(block.body)
            relaxation = find_named_block(block.body, "relaxationFactors")
            summary[algorithm] = {
                "entries": entries,
                "relaxationFactors": _relaxation_summary(_resolve_alias_body(text, relaxation.body) if relaxation else ""),
            }
    top_relaxation = find_named_block(text, "relaxationFactors")
    if top_relaxation:
        summary["relaxationFactors"] = _relaxation_summary(_resolve_alias_body(text, top_relaxation.body))
    return summary


def _resolve_alias_body(text: str, body: str) -> str:
    alias = body.strip().rstrip(";")
    if not alias.startswith("$"):
        return body
    block = find_named_block(text, alias[1:])
    return block.body if block else body


def _relaxation_summary(body: str) -> dict[str, dict[str, str]]:
    if not body:
        return {}
    result = {}
    for name in ("fields", "equations"):
        block = find_named_block(body, name)
        result[name] = primitive_entries(block.body) if block else {}
    return result


def _solver_records(text: str) -> list[dict[str, object]]:
    records = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    solve_pattern = re.compile(
        r"Solving for\s+([A-Za-z_][\w.\-]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+([0-9]+)",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        solve_match = solve_pattern.search(line)
        if solve_match:
            records.append(
                {
                    "time": current_time,
                    "field": solve_match.group(1),
                    "initial_residual": _safe_float(solve_match.group(2)),
                    "final_residual": _safe_float(solve_match.group(3)),
                    "iterations": int(solve_match.group(4)),
                }
            )
    return records


def _continuity_records(text: str) -> list[dict[str, float | None]]:
    records = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    continuity_pattern = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([^,]+),\s*global\s*=\s*([^,]+),\s*cumulative\s*=\s*([^\s]+)",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        match = continuity_pattern.search(line)
        if match:
            records.append(
                {
                    "time": current_time,
                    "sum_local": _safe_float(match.group(1)),
                    "global": _safe_float(match.group(2)),
                    "cumulative": _safe_float(match.group(3)),
                }
            )
    return records


def _bounding_records(text: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    bounding_pattern = re.compile(
        r"bounding\s+([A-Za-z_][\w.\-]*)\s*,\s*min:\s*([^\s]+)\s+max:\s*([^\s]+)\s+average:\s*([^\s]+)",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        match = bounding_pattern.search(line)
        if match:
            records.append(
                {
                    "time": current_time,
                    "field": match.group(1),
                    "min": _safe_float(match.group(2)),
                    "max": _safe_float(match.group(3)),
                    "average": _safe_float(match.group(4)),
                }
            )
    return records


def _pressure_control_records(text: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    max_pattern = re.compile(r"pressureControl\s*:\s*p\s+max\s+([^\s]+)", flags=re.IGNORECASE)
    min_pattern = re.compile(r"pressureControl\s*:\s*p\s+min\s+([^\s]+)", flags=re.IGNORECASE)
    pending: dict[str, object] | None = None
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        max_match = max_pattern.search(line)
        if max_match:
            pending = {"time": current_time, "p_max": _safe_float(max_match.group(1)), "p_min": None}
            records.append(pending)
            continue
        min_match = min_pattern.search(line)
        if min_match:
            if pending is not None and pending.get("time") == current_time and pending.get("p_min") is None:
                pending["p_min"] = _safe_float(min_match.group(1))
            else:
                pending = {"time": current_time, "p_max": None, "p_min": _safe_float(min_match.group(1))}
                records.append(pending)
    return records


def _courant_records(text: str) -> list[dict[str, float | None]]:
    records: list[dict[str, float | None]] = []
    current_time: float | None = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*(" + NUMBER_RE + r")\s*$")
    co_pattern = re.compile(
        r"Mean\s+and\s+max\s+Courant\s+Numbers\s*=\s*("
        + NUMBER_RE
        + r")\s+("
        + NUMBER_RE
        + r")",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.search(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        co_match = co_pattern.search(line)
        if co_match:
            records.append(
                {
                    "time": current_time,
                    "mean": _safe_float(co_match.group(1)),
                    "max": _safe_float(co_match.group(2)),
                }
            )
    return records


def _instability_indicators(
    equation_records: list[dict[str, object]],
    continuity_records: list[dict[str, float | None]],
    bounding_records: list[dict[str, object]],
    pressure_control_records: list[dict[str, object]],
    courant_records: list[dict[str, float | None]],
    text: str,
) -> dict[str, object]:
    max_iterations = max((int(record["iterations"]) for record in equation_records), default=0)
    pressure_records = [
        record
        for record in equation_records
        if str(record.get("field", "")).lower() in {"p", "p_rgh", "pd", "rho"}
    ]
    pressure_records_at_limit = [
        record
        for record in pressure_records
        if int(record.get("iterations") or 0) >= 1000
    ]
    high_iteration_fields = sorted(
        {
            _canonical_solver_field(str(record["field"]))
            for record in equation_records
            if int(record["iterations"]) >= 100
        }
    )
    raw_high_iteration_fields = sorted(
        {
            str(record["field"])
            for record in equation_records
            if int(record["iterations"]) >= 100
        }
    )
    max_continuity = max(
        (
            abs(value)
            for record in continuity_records
            for value in (record.get("sum_local"), record.get("global"), record.get("cumulative"))
            if value is not None
        ),
        default=None,
    )
    negative_bounding_fields = sorted(
        {
            str(record["field"])
            for record in bounding_records
            if (_safe_float(record.get("min")) or 0.0) < 0.0
        }
    )
    turbulence_bounding_fields = sorted(
        field
        for field in negative_bounding_fields
        if field.lower() in {"epsilon", "k", "omega", "nut", "nutilda", "alphat"}
    )
    lowered = text.lower()
    max_pressure_control_pmax = max(
        (
            value
            for record in pressure_control_records
            for value in (_safe_float(record.get("p_max")),)
            if value is not None
        ),
        default=None,
    )
    min_pressure_control_pmin = min(
        (
            value
            for record in pressure_control_records
            for value in (_safe_float(record.get("p_min")),)
            if value is not None
        ),
        default=None,
    )
    max_courant = max(
        (
            value
            for record in courant_records
            for value in (_safe_float(record.get("max")),)
            if value is not None
        ),
        default=None,
    )
    return {
        "max_iterations": max_iterations,
        "high_iteration_fields": high_iteration_fields,
        "raw_high_iteration_fields": raw_high_iteration_fields,
        "max_continuity_error": max_continuity,
        "max_pressure_control_pmax": max_pressure_control_pmax,
        "min_pressure_control_pmin": min_pressure_control_pmin,
        "pressure_control_records": pressure_control_records[-8:],
        "max_courant_number": max_courant,
        "has_negative_initial_temperature": bool(
            re.search(r"Negative initial temperature\s+T0:\s*" + NUMBER_RE, text, flags=re.IGNORECASE)
        ),
        "has_fpe": _has_runtime_fpe(text),
        "pressure_linear_solver_fpe_stack": _has_pressure_linear_solver_fpe_stack(text),
        "has_nan_or_inf": bool(re.search(r"(?<![A-Za-z0-9_])(?:nan|inf)(?![A-Za-z0-9_])", lowered)),
        "negative_bounding_fields": negative_bounding_fields,
        "turbulence_bounding_fields": turbulence_bounding_fields,
        "has_negative_turbulence_bounding": bool(turbulence_bounding_fields),
        "pressure_solver_stress": bool(pressure_records_at_limit),
        "pressure_solver_stress_records": pressure_records_at_limit[-8:],
    }


def _canonical_solver_field(field: str) -> str:
    if re.fullmatch(r"U[xyz]", str(field)):
        return "U"
    return str(field)


def _repair_hypotheses(indicators: dict[str, object]) -> list[dict[str, object]]:
    hypotheses: list[dict[str, object]] = []
    if indicators.get("pressure_linear_solver_fpe_stack") or indicators.get("pressure_solver_stress"):
        hypotheses.append(
            {
                "type": "pressure_linear_solver_stress",
                "priority": "high",
                "evidence": {
                    "pressure_linear_solver_fpe_stack": indicators.get("pressure_linear_solver_fpe_stack"),
                    "pressure_solver_stress": indicators.get("pressure_solver_stress"),
                    "pressure_solver_stress_records": indicators.get("pressure_solver_stress_records"),
                },
                "recommended_tools": ["validate_case_static", "set_pressure_solver_fallback"],
                "guidance": (
                    "Treat this as a numerical linear-solver control issue first; do not change physical "
                    "initial fields until pressure solver compatibility and fallback have been checked."
                ),
            }
        )
    max_courant = _safe_float(indicators.get("max_courant_number"))
    if max_courant is not None and max_courant > 1.0:
        hypotheses.append(
            {
                "type": "courant_timestep_instability",
                "priority": "high" if max_courant > 10.0 else "medium",
                "evidence": {"max_courant_number": max_courant},
                "recommended_tools": ["set_solver_smoke_controls", "inspect_numerical_settings"],
                "guidance": (
                    "For smoke testing, reduce deltaT/maxCo before changing model or field magnitudes; "
                    "this is especially important for transient compressible cases."
                ),
            }
        )
    if indicators.get("has_negative_initial_temperature"):
        hypotheses.append(
            {
                "type": "thermophysical_initial_field_inconsistency",
                "priority": "high",
                "evidence": {"has_negative_initial_temperature": True},
                "recommended_tools": ["validate_case_static", "reconcile_perfect_gas_energy_temperature"],
                "guidance": (
                    "Check deterministic T/e or T/h thermophysical consistency first. Use closed-form "
                    "reconciliation only when static validation proves the contract."
                ),
            }
        )
    max_p = _safe_float(indicators.get("max_pressure_control_pmax"))
    min_p = _safe_float(indicators.get("min_pressure_control_pmin"))
    if (max_p is not None and max_p > 1.0e7) or (min_p is not None and min_p < 0.0):
        hypotheses.append(
            {
                "type": "compressible_pressure_thermo_overshoot",
                "priority": "high",
                "evidence": {
                    "max_pressure_control_pmax": max_p,
                    "min_pressure_control_pmin": min_p,
                    "pressure_control_records": indicators.get("pressure_control_records"),
                },
                "recommended_tools": [
                    "validate_case_static",
                    "inspect_initial_fields",
                    "inspect_boundary_condition_health",
                    "inspect_numerical_settings",
                ],
                "guidance": (
                    "For rho* compressible RANS cases, pressure overshoot usually means absolute pressure, "
                    "thermal fields, back-pressure/freestream patches, or turbulence scales must be audited "
                    "before generic relaxation-only repair."
                ),
            }
        )
    if indicators.get("has_negative_turbulence_bounding"):
        hypotheses.append(
            {
                "type": "turbulence_startup_bounding",
                "priority": "high",
                "evidence": {
                    "turbulence_bounding_fields": indicators.get("turbulence_bounding_fields"),
                    "negative_bounding_fields": indicators.get("negative_bounding_fields"),
                },
                "recommended_tools": [
                    "validate_case_static",
                    "inspect_initial_fields",
                    "inspect_boundary_condition_health",
                    "set_limited_nonorthogonal_schemes",
                    "set_simple_numerical_stabilization",
                ],
                "guidance": (
                    "Audit k/epsilon/omega/nut consistency and patch roles first. If values were guessed, "
                    "derive one coherent turbulence scale from explicit Uref, intensity, and length-scale "
                    "evidence; otherwise prefer bounded numerics before changing physical magnitudes."
                ),
            }
        )
    max_continuity = _safe_float(indicators.get("max_continuity_error"))
    if max_continuity is not None and max_continuity > 1.0:
        hypotheses.append(
            {
                "type": "pressure_velocity_coupling_instability",
                "priority": "medium",
                "evidence": {"max_continuity_error": max_continuity},
                "recommended_tools": [
                    "inspect_boundary_condition_health",
                    "set_simple_numerical_stabilization",
                    "set_limited_nonorthogonal_schemes",
                ],
                "guidance": (
                    "Large continuity errors point to pressure/velocity coupling, outlet/backflow roles, "
                    "or aggressive numerics. Stabilize one of those directions at a time."
                ),
            }
        )
    if not hypotheses and indicators.get("has_fpe"):
        hypotheses.append(
            {
                "type": "unclassified_fpe",
                "priority": "medium",
                "evidence": {"has_fpe": True},
                "recommended_tools": [
                    "validate_case_static",
                    "inspect_initial_fields",
                    "inspect_boundary_condition_health",
                    "inspect_numerical_settings",
                ],
                "guidance": (
                    "The log confirms an FPE but lacks a dominant scalar symptom. Inspect fields, boundary "
                    "roles, and numerical dictionaries before editing."
                ),
            }
        )
    return hypotheses


def _has_runtime_fpe(text: str) -> bool:
    lowered = text.lower()
    if "[stack trace]" in lowered and "foam::sigfpe::sighandler" in lowered:
        return True
    return any(
        "floating point exception" in line.lower()
        and "trapping enabled" not in line.lower()
        and "foam_sigfpe" not in line.lower()
        for line in text.splitlines()
    )


def _has_pressure_linear_solver_fpe_stack(text: str) -> bool:
    lowered = text.lower()
    if not _has_runtime_fpe(text):
        return False
    pressure_solver_markers = (
        "foam::gamgsolver",
        "foam::symgaussseidelsmoother",
        "foam::fvmesh::solve",
        "foam::fvmatrix<double>::solvesegregated",
    )
    if not any(marker in lowered for marker in pressure_solver_markers):
        return False
    return "solving for p" not in lowered or "gamg" in lowered


def _last_solver_time(text: str) -> float | None:
    values = []
    for match in re.finditer(r"(?m)^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$", text):
        value = _safe_float(match.group(1))
        if value is not None:
            values.append(value)
    return values[-1] if values else None


def _last_time_before(text: str, pattern: str) -> float | None:
    index = text.find(pattern)
    if index < 0:
        return None
    return _last_solver_time(text[:index])


def _mesh_type(mesh_patches: list[dict[str, object]], patch_name: str) -> str | None:
    for patch in mesh_patches:
        if patch.get("name") == patch_name:
            return str(patch.get("type") or "")
    return None


def _infer_patch_role(name: str, mesh_type: str) -> str:
    lowered = name.lower()
    mesh_type_lower = mesh_type.lower()
    if mesh_type_lower == "empty" or lowered in {"front", "back", "frontandback"}:
        return "empty"
    if mesh_type_lower == "wall" or any(token in lowered for token in ("wall", "wing", "body", "hump", "plate")):
        return "wall"
    if "outlet" in lowered:
        return "outlet"
    if any(token in lowered for token in ("inlet", "jet", "coflow", "freestream", "airintake")):
        return "inlet"
    if any(token in lowered for token in ("symmetry", "center", "top", "bottom", "farfield")):
        return "farfield_or_symmetry"
    return "unknown"


def _boundary_entry_risks(
    patch_name: str,
    role: str,
    field_name: str,
    entry: dict[str, object],
) -> list[dict[str, object]]:
    risks: list[dict[str, object]] = []
    patch_type = str(entry.get("type") or "")
    value = str(entry.get("value") or "")
    if role == "inlet" and field_name == "U" and patch_type == "zeroGradient":
        risks.append(
            {
                "type": "inlet_velocity_zero_gradient",
                "severity": "high",
                "patch": patch_name,
                "field": field_name,
                "entry_type": patch_type,
                "message": f"inlet-like patch {patch_name} uses zeroGradient for U",
                "safe_next_step": "inspect requirement/reference before assigning physical inlet velocity",
            }
        )
    if field_name == "U" and patch_type == "freestreamVelocity":
        freestream_value = str(entry.get("freestreamValue") or "").strip()
        value = str(entry.get("value") or "").strip()
        zero_entries = []
        if _vector_is_zero(freestream_value):
            zero_entries.append("freestreamValue")
        if not freestream_value and _vector_is_zero(value):
            zero_entries.append("value")
        if zero_entries:
            risks.append(
                {
                    "type": "freestream_velocity_zero_vector",
                    "severity": "high",
                    "patch": patch_name,
                    "field": field_name,
                    "entry_type": patch_type,
                    "zero_entries": zero_entries,
                    "value": value,
                    "freestreamValue": freestream_value,
                    "message": (
                        f"patch {patch_name} uses freestreamVelocity with zero "
                        f"{', '.join(zero_entries)}, which can trigger divide-by-zero in updateCoeffs"
                    ),
                    "safe_next_step": "derive a non-zero freestream direction from requirement/reference before editing U",
                }
            )
    if role == "outlet" and field_name in {"p", "p_rgh"} and patch_type == "zeroGradient":
        risks.append(
            {
                "type": "outlet_pressure_zero_gradient",
                "severity": "medium",
                "patch": patch_name,
                "field": field_name,
                "entry_type": patch_type,
                "message": f"outlet-like patch {patch_name} uses zeroGradient for pressure",
                "safe_next_step": "verify whether another pressure reference is present before changing pressure BC",
            }
        )
    if role == "wall" and field_name in {"k", "epsilon", "omega"} and patch_type == "zeroGradient":
        risks.append(
            {
                "type": "wall_turbulence_zero_gradient",
                "severity": "medium",
                "patch": patch_name,
                "field": field_name,
                "entry_type": patch_type,
                "message": f"wall-like patch {patch_name} uses zeroGradient for turbulence field {field_name}",
                "safe_next_step": "compare against wall-function requirements before editing",
            }
        )
    if field_name in {"k", "epsilon", "omega", "T", "e"} and "-" in value:
        risks.append(
            {
                "type": "negative_boundary_value_literal",
                "severity": "high",
                "patch": patch_name,
                "field": field_name,
                "entry_type": patch_type,
                "value": value,
                "message": f"boundary value for {field_name} on {patch_name} contains a negative literal",
            }
        )
    return risks


def _field_scale_risks(
    patch_name: str,
    role: str,
    field_name: str,
    field_info: dict[str, object],
    entry: dict[str, object],
) -> list[dict[str, object]]:
    if role != "inlet" or field_name != "U":
        return []
    internal = field_info.get("internalField_parsed") if isinstance(field_info, dict) else None
    if not isinstance(internal, dict):
        return []
    internal_magnitude = _safe_float(internal.get("magnitude"))
    boundary_key, boundary_value = _preferred_boundary_value(entry)
    if not boundary_key or not isinstance(boundary_value, dict):
        return []
    boundary_magnitude = _safe_float(boundary_value.get("magnitude"))
    if boundary_magnitude is None or internal_magnitude is None:
        return []
    if boundary_magnitude < 10.0:
        return []
    if internal_magnitude <= 1e-12:
        return [
            {
                "type": "inlet_velocity_initial_jump",
                "severity": "medium" if boundary_magnitude < 100.0 else "high",
                "patch": patch_name,
                "field": field_name,
                "entry_key": boundary_key,
                "internal_magnitude": internal_magnitude,
                "boundary_magnitude": boundary_magnitude,
                "message": (
                    f"inlet-like patch {patch_name} imposes U magnitude {boundary_magnitude:g} "
                    "from a near-zero internal velocity field"
                ),
                "safe_next_step": (
                    "compare U internalField and inlet value against the requirement/reference before changing physical velocity"
                ),
            }
        ]
    ratio = boundary_magnitude / max(internal_magnitude, 1e-12)
    if ratio < 20.0:
        return []
    return [
        {
            "type": "inlet_velocity_initial_jump",
            "severity": "medium",
            "patch": patch_name,
            "field": field_name,
            "entry_key": boundary_key,
            "internal_magnitude": internal_magnitude,
            "boundary_magnitude": boundary_magnitude,
            "magnitude_ratio": ratio,
            "message": (
                f"inlet-like patch {patch_name} imposes U magnitude {boundary_magnitude:g}, "
                f"about {ratio:g} times the internal velocity magnitude"
            ),
            "safe_next_step": (
                "compare U internalField and inlet value against the requirement/reference before changing physical velocity"
            ),
        }
    ]


def _global_field_scale_risks(
    role_by_patch: dict[str, str],
    field_map: dict[str, object],
) -> list[dict[str, object]]:
    u_info = field_map.get("U") if isinstance(field_map, dict) else None
    if not isinstance(u_info, dict):
        return []
    internal = u_info.get("internalField_parsed")
    if not isinstance(internal, dict):
        return []
    internal_magnitude = _safe_float(internal.get("magnitude"))
    if internal_magnitude is None or internal_magnitude < 50.0:
        return []
    boundary = u_info.get("boundaryField")
    if not isinstance(boundary, dict):
        return []
    zero_candidates: list[tuple[str, str]] = []
    nonzero_candidates: list[tuple[str, str, float]] = []
    for patch_name, entry in boundary.items():
        if not isinstance(entry, dict):
            continue
        role = role_by_patch.get(str(patch_name), "unknown")
        if role in {"wall", "empty"}:
            continue
        for key in ("freestreamValue", "value", "inletValue", "uniformValue"):
            parsed = entry.get(f"{key}_parsed")
            if not isinstance(parsed, dict) or parsed.get("kind") != "vector":
                continue
            magnitude = _safe_float(parsed.get("magnitude"))
            if magnitude is None:
                continue
            if magnitude <= 1e-12:
                zero_candidates.append((str(patch_name), key))
            else:
                nonzero_candidates.append((str(patch_name), key, magnitude))
    if nonzero_candidates or not zero_candidates:
        return []
    patch_name, entry_key = _preferred_zero_velocity_candidate(role_by_patch, zero_candidates)
    return [
        {
            "type": "velocity_internal_field_exceeds_zero_boundary_values",
            "severity": "high",
            "patch": patch_name,
            "field": "U",
            "entry_key": entry_key,
            "internal_magnitude": internal_magnitude,
            "boundary_magnitude": 0.0,
            "message": (
                f"U internalField magnitude {internal_magnitude:g} is large, while explicit non-wall "
                "U boundary vector values are zero and no non-zero boundary vector value is present"
            ),
            "safe_next_step": (
                "if this is only a smoke/startup run, copy an existing zero boundary vector to internalField instead of inventing a velocity"
            ),
        }
    ]


def _preferred_zero_velocity_candidate(
    role_by_patch: dict[str, str],
    candidates: list[tuple[str, str]],
) -> tuple[str, str]:
    role_rank = {"inlet": 0, "farfield_or_symmetry": 1, "outlet": 2, "unknown": 3}
    key_rank = {"value": 0, "freestreamValue": 1, "inletValue": 2, "uniformValue": 3}
    return min(
        candidates,
        key=lambda item: (
            role_rank.get(role_by_patch.get(item[0], "unknown"), 4),
            key_rank.get(item[1], 9),
            item[0],
        ),
    )


def _important_field_entries(text: str) -> dict[str, str]:
    entries = primitive_entries(text)
    cleaned = strip_foam_comments(text)
    for key in IMPORTANT_FIELD_ENTRIES:
        match = re.search(rf"(?:^|[;{{}}\n])\s*{re.escape(key)}\s+([^;{{}}]+);", cleaned)
        if match:
            entries[key] = match.group(1).strip()
    return entries


def _preferred_boundary_value(entry: dict[str, object]) -> tuple[str | None, dict[str, object] | None]:
    for key in ("freestreamValue", "value", "inletValue", "uniformValue"):
        parsed = entry.get(f"{key}_parsed")
        if isinstance(parsed, dict):
            return key, parsed
    return None, None


def _vector_is_zero(value: str) -> bool:
    components = _vector_components(value)
    return components is not None and all(abs(item) <= 1e-15 for item in components)


def _vector_components(value: str) -> list[float] | None:
    match = re.search(r"\(([^\)]*)\)", value)
    if not match:
        return None
    parts = match.group(1).split()
    if len(parts) != 3:
        return None
    try:
        return [float(item) for item in parts]
    except ValueError:
        return None


def _parse_uniform_value(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    text = str(value).strip().rstrip(";")
    vector = _vector_components(text)
    if vector is not None:
        return {
            "kind": "vector",
            "components": vector,
            "magnitude": sum(item * item for item in vector) ** 0.5,
        }
    match = re.fullmatch(r"(?:uniform\s+)?([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", text)
    if not match:
        return None
    scalar = float(match.group(1))
    return {"kind": "scalar", "value": scalar, "magnitude": abs(scalar)}


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None
