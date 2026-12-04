from __future__ import annotations

import re
from pathlib import Path

from evocfd.contracts import FailureSignature

_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def analyze_log_text(log_text: str, *, solver: str | None = None) -> list[FailureSignature]:
    signatures: list[FailureSignature] = []
    seen: set[str] = set()
    tail = tail_text(log_text, max_lines=120)
    context_tags = _context_physics_tags(log_text)

    missing_file_patterns = [
        ("missing_file", re.compile(r"cannot find file\s+\"?([^\"\n]+)\"?", re.IGNORECASE)),
        ("include_file_missing", re.compile(r"cannot open include file\s+\"?([^\"\n]+)\"?", re.IGNORECASE)),
    ]
    for error_type, pattern in missing_file_patterns:
        for match in pattern.finditer(log_text):
            file_name = _clean_file(match.group(1))
            _append_signature(
                signatures,
                seen,
                FailureSignature(
                    error_type=error_type,
                    solver=solver,
                    mentioned_files=[file_name],
                    log_patterns=[match.group(0)],
                    evidence={"tail": tail},
                )
            )

    fa_mesh_missing = re.search(
        r"Cannot find file\s+\"?faceLabels\"?\s+in directory\s+\"?(?:finite-area/)?faMesh\"?",
        log_text,
        flags=re.IGNORECASE,
    )
    if fa_mesh_missing:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="missing_fa_mesh",
                solver=solver,
                mentioned_files=[
                    "constant/finite-area/faMesh/faceLabels",
                    "system/finite-area/faMeshDefinition",
                ],
                log_patterns=[fa_mesh_missing.group(0)],
                evidence={
                    "required_utility": "makeFaMesh",
                    "generated_directory": "constant/finite-area/faMesh",
                    "tail": tail,
                },
            ),
        )

    entry_pattern = re.compile(r"Entry '([^']+)' not found in dictionary \"([^\"]+)\"")
    for entry, dictionary_path in entry_pattern.findall(log_text):
        category = "missing_dictionary_entry"
        if _is_fv_dictionary(dictionary_path, "fvSchemes"):
            category = "missing_fvschemes_entry"
        elif _is_fv_dictionary(dictionary_path, "fvSolution"):
            category = "missing_fvsolution_entry"
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type=category,
                solver=solver,
                error_location=_clean_file(dictionary_path),
                mentioned_files=[_dictionary_to_case_file(dictionary_path)],
                log_patterns=[f"Entry '{entry}' not found"],
                evidence={"entry": entry, "dictionary_path": dictionary_path, "tail": tail},
            ),
        )

    missing_object = re.search(
        r"failed lookup of\s+([A-Za-z0-9_.\-]+)\s+\(objectRegistry\s+([A-Za-z0-9_.\-]+)\)",
        log_text,
        flags=re.IGNORECASE,
    )
    if missing_object:
        object_name = missing_object.group(1)
        mentioned = [f"constant/{object_name}"] if object_name.endswith("Properties") else []
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="missing_dictionary_object",
                solver=solver,
                mentioned_files=mentioned,
                log_patterns=[missing_object.group(0)],
                evidence={
                    "object_name": object_name,
                    "registry": missing_object.group(2),
                    "tail": tail,
                },
            ),
        )

    undefined = re.search(r"keyword\s+([A-Za-z0-9_.\-]+)\s+is undefined in dictionary\s+([^\n]+)", log_text)
    if undefined:
        error_location = _clean_file(undefined.group(2).strip())
        error_type = "missing_dictionary_entry"
        if _is_fv_dictionary(error_location, "fvSchemes"):
            error_type = "missing_fvschemes_entry"
        elif _is_fv_dictionary(error_location, "fvSolution"):
            error_type = "missing_fvsolution_entry"
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type=error_type,
                solver=solver,
                error_location=error_location,
                mentioned_files=[_dictionary_to_case_file(error_location)],
                log_patterns=[undefined.group(0)],
                evidence={"entry": undefined.group(1), "tail": tail},
            )
        )

    invalid_solver = re.search(
        r"Unknown\s+(symmetric|asymmetric)?\s*matrix solver type\s+([A-Za-z0-9_]+)",
        log_text,
        flags=re.IGNORECASE,
    )
    if invalid_solver:
        location = _extract_file_location(log_text) or "system/fvSolution"
        matrix_type = (invalid_solver.group(1) or "unknown").lower()
        invalid_name = invalid_solver.group(2)
        mentioned = [_dictionary_to_case_file(location)]
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="invalid_solver_type",
                solver=solver,
                error_location=location,
                mentioned_files=mentioned,
                log_patterns=[invalid_solver.group(0)],
                evidence={
                    "invalid_solver": invalid_name,
                    "matrix_type": matrix_type,
                    "tail": tail,
                },
            ),
        )

    invalid_preconditioner = re.search(
        r"Unknown\s+(symmetric|asymmetric)?\s*matrix preconditioner type\s+([A-Za-z0-9_]+)",
        log_text,
        flags=re.IGNORECASE,
    )
    if invalid_preconditioner:
        location = _extract_file_location(log_text) or "system/fvSolution"
        matrix_type = (invalid_preconditioner.group(1) or "unknown").lower()
        invalid_name = invalid_preconditioner.group(2)
        mentioned = [_dictionary_to_case_file(location)]
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="invalid_preconditioner_type",
                solver=solver,
                error_location=location,
                mentioned_files=mentioned,
                log_patterns=[invalid_preconditioner.group(0)],
                evidence={
                    "invalid_preconditioner": invalid_name,
                    "matrix_type": matrix_type,
                    "tail": tail,
                },
            ),
        )

    invalid_file_name = re.search(
        r"fileName::stripInvalid\(\) called for invalid fileName\s+([^\n]+)",
        log_text,
    )
    if invalid_file_name:
        location = _clean_file(invalid_file_name.group(1))
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="dictionary_invalid_file_name_expansion",
                solver=solver,
                error_location=location,
                mentioned_files=[_dictionary_to_case_file(location)],
                log_patterns=["fileName::stripInvalid"],
                evidence={
                    "invalid_file_name": location,
                    "tail": tail,
                },
            ),
        )

    if re.search(r"FOAM FATAL IO ERROR|wrong token type|ill defined primitiveEntry", log_text):
        location = _extract_file_location(log_text)
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="dictionary_parse_error",
                solver=solver,
                error_location=location,
                mentioned_files=[location] if location else [],
                log_patterns=["FOAM FATAL IO ERROR"],
                evidence={"tail": tail},
            )
        )

    internal_field_syntax = re.search(
        r"Expected keyword 'uniform' or 'nonuniform'.*?file:\s+([^\n\r]+)",
        log_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if internal_field_syntax:
        location = _clean_file(internal_field_syntax.group(1))
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="invalid_internal_field_syntax",
                solver=solver,
                error_location=location,
                mentioned_files=[_dictionary_to_case_file(location)],
                log_patterns=["Expected keyword 'uniform' or 'nonuniform'"],
                evidence={
                    "file": location,
                    "repair_hint": "preserve the scalar/vector value and add the required uniform/nonuniform keyword",
                    "tail": tail,
                },
            ),
        )

    dimension_provided = re.search(
        r"The dimensions\s+(\[[^\]]+\])\s+provided do not match the expected dimensions\s+(\[[^\]]+\])",
        log_text,
        flags=re.IGNORECASE,
    )
    dimension_different = re.search(
        r"Different dimensions for\s+'([^']+)'\s*.*?dimensions\s*:\s*(\[[^\]]+\])\s*!=\s*(\[[^\]]+\])",
        log_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if dimension_provided or dimension_different:
        location = _extract_file_location(log_text)
        field_name = _last_read_field(log_text)
        if dimension_provided:
            found_dimensions = dimension_provided.group(1)
            expected_dimensions = dimension_provided.group(2)
            operation = None
        else:
            operation = dimension_different.group(1)
            found_dimensions = dimension_different.group(2)
            expected_dimensions = dimension_different.group(3)
        mentioned = []
        if location:
            mentioned.append(_dictionary_to_case_file(location))
        elif field_name:
            mentioned.append(f"0/{field_name}")
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="field_dimension_mismatch",
                solver=solver,
                error_location=location,
                mentioned_files=mentioned,
                log_patterns=["dimension mismatch"],
                evidence={
                    "field": field_name,
                    "operation": operation,
                    "found_dimensions": found_dimensions,
                    "expected_dimensions": expected_dimensions,
                    "tail": tail,
                    "repair_hint": "use same-field reference or current solver evidence; do not guess pressure dimensions from field name alone",
                },
            ),
        )

    unknown_patch_field = re.search(
        r"Unknown patchField type\s+([A-Za-z_][\w.\-]*)\s+for patch type\s+([A-Za-z_][\w.\-]*)",
        log_text,
        flags=re.IGNORECASE,
    )
    if unknown_patch_field:
        location = _strip_location_line_suffix(_extract_file_location(log_text))
        valid_types = _extract_valid_patch_field_types(log_text)
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="invalid_patch_field_type",
                solver=solver,
                error_location=location,
                mentioned_files=[location] if location else [],
                log_patterns=[unknown_patch_field.group(0)],
                evidence={
                    "invalid_patch_field_type": unknown_patch_field.group(1),
                    "patch_type": unknown_patch_field.group(2),
                    "valid_patch_field_types": valid_types[:120],
                    "tail": tail,
                },
            ),
        )

    wrong_token = re.search(r"Wrong token type\s*-\s*([^.\n]+)", log_text, flags=re.IGNORECASE)
    if wrong_token:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="wrong_token_type",
                solver=solver,
                error_location=_extract_file_location(log_text),
                log_patterns=[wrong_token.group(0)],
                evidence={"detail": wrong_token.group(1).strip(), "tail": tail},
            ),
        )

    bad_cast = re.search(r"Attempt to cast type\s+([^\n]+)|bad_cast", log_text, flags=re.IGNORECASE)
    if bad_cast:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="bad_cast",
                solver=solver,
                log_patterns=[bad_cast.group(0)],
                evidence={"tail": tail},
            ),
        )

    if re.search(r"Unable to find turbulence model in the database", log_text, flags=re.IGNORECASE):
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="turbulence_model_missing",
                solver=solver,
                mentioned_files=["constant/turbulenceProperties"],
                log_patterns=["Unable to find turbulence model in the database"],
                evidence={"tail": tail},
            ),
        )

    implicit_vector = re.search(r"Implicit option is not allowed for type:\s*vector", log_text, flags=re.IGNORECASE)
    if implicit_vector:
        field_name = _last_read_field(log_text)
        mentioned_files = [f"0/{field_name}"] if field_name else []
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="implicit_option_not_allowed_for_vector",
                solver=solver,
                mentioned_files=mentioned_files,
                log_patterns=[implicit_vector.group(0)],
                evidence={
                    "field": field_name,
                    "field_class": "volVectorField",
                    "tail": tail,
                },
            ),
        )

    fvoption = re.search(r"Unknown fvOption type\s+([A-Za-z0-9_]+)", log_text, flags=re.IGNORECASE)
    if fvoption:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="unknown_fvoption_type",
                solver=solver,
                mentioned_files=["constant/fvOptions", "system/fvOptions"],
                log_patterns=[fvoption.group(0)],
                evidence={"fvoption_type": fvoption.group(1), "tail": tail},
            ),
        )

    unknown_mixture_model = re.search(
        r"Unknown\s+([A-Za-z0-9_]+Model)\s+type\s+([A-Za-z0-9_.\-]+)",
        log_text,
        flags=re.IGNORECASE,
    )
    if unknown_mixture_model:
        location = _extract_file_location(log_text)
        valid_match = re.search(
            r"Valid\s+" + re.escape(unknown_mixture_model.group(1)) + r"\s+types\s*:\s*(?:\d+\s*)?\(([^)]*)\)",
            log_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="invalid_model_type",
                solver=solver,
                error_location=location,
                mentioned_files=[_dictionary_to_case_file(location)] if location else ["constant/transportProperties"],
                log_patterns=[unknown_mixture_model.group(0)],
                evidence={
                    "model_family": unknown_mixture_model.group(1),
                    "invalid_model": unknown_mixture_model.group(2),
                    "valid_models": _split_valid_word_list(valid_match.group(1)) if valid_match else [],
                    "tail": tail,
                },
            ),
        )

    sample_cell = re.search(r"Sample cell could not be found at position\s+\(([^\)]+)\)", log_text)
    if sample_cell:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="function_object_sample_cell_missing",
                solver=solver,
                mentioned_files=["system/controlDict"],
                log_patterns=[sample_cell.group(0)],
                evidence={
                    "sample_position": sample_cell.group(1).strip(),
                    "repair_hint": "clear_controlDict_functions_for_setup_smoke",
                    "tail": tail,
                },
            ),
        )

    sampled_lookup = re.search(
        r"failed lookup of\s+([A-Za-z0-9_.\-]+)\s+\(objectRegistry functionObjectObjects\)",
        log_text,
        flags=re.IGNORECASE,
    )
    missing_subregions = sorted(set(re.findall(r'Could not locate subRegion\s+"([^"]+)"', log_text)))
    if sampled_lookup or missing_subregions:
        sampled_objects = sorted(set(([sampled_lookup.group(1)] if sampled_lookup else []) + missing_subregions))
        patterns = []
        if sampled_lookup:
            patterns.append(sampled_lookup.group(0))
        patterns.extend([f'Could not locate subRegion "{item}"' for item in missing_subregions])
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="function_object_sampled_object_missing",
                solver=solver,
                mentioned_files=["system/controlDict"],
                log_patterns=patterns,
                evidence={
                    "sampled_objects": sampled_objects,
                    "repair_hint": "inspect controlDict functions and disable or repair only the offending functionObject",
                    "tail": tail,
                },
            ),
        )

    primitive_stream = re.search(
        r"Attempt to return stream of primitives from a dictionary entry:\s*([A-Za-z_][\w.\-]*)",
        log_text,
        flags=re.IGNORECASE,
    )
    primitive_file = re.search(r"file:\s+([^\n\r]+)", log_text, flags=re.IGNORECASE)
    if primitive_stream:
        file_text = primitive_file.group(1).strip() if primitive_file else ""
        parts = file_text.replace("\\", "/").split("/")
        mentioned_file = "/".join(parts[:2]) if len(parts) >= 2 and parts[0] in {"constant", "system", "0"} else ""
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="dictionary_entry_expected_primitive",
                solver=solver,
                mentioned_files=[mentioned_file or "constant/thermophysicalProperties"],
                log_patterns=[primitive_stream.group(0)],
                evidence={
                    "entry_name": primitive_stream.group(1),
                    "file": file_text,
                    "tail": tail,
                },
            ),
        )

    patch_match = re.search(
        r"patch type\s+([A-Za-z0-9_]+)\s+not constraint type\s+([A-Za-z0-9_]+)|"
        r"Cannot cast type\s+([A-Za-z0-9_]+)\s+to type\s+([A-Za-z0-9_]+)",
        log_text,
    )
    if patch_match:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="patch_constraint_mismatch",
                solver=solver,
                log_patterns=[patch_match.group(0)],
                evidence={"tail": tail},
            )
        )

    patch_face = re.search(
        r"Face\s+(\d+)\s+not found in any of the patches\s+\(([^\)]*)\).*?"
        r"The patches appear to be inconsistent with the mesh\s*:\s*internalFaces:(\d+)\s+total number of faces:(\d+)",
        log_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if patch_face:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="mesh_patch_face_not_found",
                solver=solver,
                mentioned_files=["constant/polyMesh/boundary"],
                log_patterns=[patch_face.group(0).splitlines()[0]],
                evidence={
                    "face": int(patch_face.group(1)),
                    "patches": patch_face.group(2).split(),
                    "internal_faces": int(patch_face.group(3)),
                    "total_faces": int(patch_face.group(4)),
                    "tail": tail,
                    "repair_hint": "inspect polyMesh boundary face ranges and wall-function patch assignments",
                },
            ),
        )

    lowered_log = log_text.lower()
    has_floating_point_exception = any(
        "floating point exception" in line.lower() and "trapping enabled" not in line.lower()
        for line in log_text.splitlines()
    ) or ("[stack trace]" in lowered_log and "foam::sigfpe::sighandler" in lowered_log)
    if has_floating_point_exception:
        mentioned_files = []
        fpe_evidence: dict[str, object] = {"tail": tail, "note": "generic signal; do not use alone for skill adoption"}
        turbulence_bounding = _negative_turbulence_bounding_before_fpe(log_text)
        if "freestreamvelocityfvpatchvectorfield::updatecoeffs" in lowered_log:
            mentioned_files = ["0/U"]
            fpe_evidence["suspected_stage"] = "freestream_velocity_boundary_update"
            fpe_evidence["boundary_condition_risk"] = "freestream_velocity_zero_vector"
            fpe_evidence["recommended_tool"] = "inspect_boundary_condition_health"
        elif turbulence_bounding:
            fields = sorted({str(record["field"]) for record in turbulence_bounding})
            mentioned_files = [f"0/{field}" for field in fields]
            mentioned_files.append("constant/turbulenceProperties")
            fpe_evidence["suspected_stage"] = "turbulence_field_bounding_before_fpe"
            fpe_evidence["bounding_fields"] = fields
            fpe_evidence["bounding_records"] = turbulence_bounding[-8:]
            fpe_evidence["recommended_tool"] = "summarize_residual_instability"
        elif "reading thermophysical properties" in lowered_log:
            mentioned_files = ["constant/thermophysicalProperties", "0/p", "0/T"]
            fpe_evidence["suspected_stage"] = "thermophysical_initialization"
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="floating_point_exception",
                solver=solver,
                mentioned_files=mentioned_files,
                log_patterns=["floating point exception", "Foam::sigFpe::sigHandler"],
                evidence=fpe_evidence,
            )
        )

    continuity_values = _continuity_error_values(log_text)
    max_continuity = max((abs(value) for value in continuity_values), default=None)
    has_nan_or_inf = bool(re.search(r"(?<![A-Za-z0-9_])(?:nan|inf)(?![A-Za-z0-9_])", lowered_log))
    if has_floating_point_exception or has_nan_or_inf or (max_continuity is not None and max_continuity >= 1e6):
        reasons = []
        if has_floating_point_exception:
            reasons.append("floating_point_exception")
        if has_nan_or_inf:
            reasons.append("nan_or_inf")
        if max_continuity is not None and max_continuity >= 1e6:
            reasons.append("continuity_error_explosion")
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="numerical_instability",
                solver=solver,
                log_patterns=reasons,
                evidence={
                    "tail": tail,
                    "reasons": reasons,
                    "max_continuity_error": max_continuity,
                    "last_solver_time": _last_solver_time(log_text),
                    "note": "runtime numerical symptom; require bounded evidence before editing files",
                },
            ),
        )

    stalled_transport = _repeated_transport_iteration_limit(log_text)
    if stalled_transport:
        fields = sorted(stalled_transport)
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="numerical_instability",
                solver=solver,
                mentioned_files=["system/fvSolution", *[f"0/{field}" for field in fields]],
                log_patterns=[
                    *[
                        f"Solving for {field}"
                        for field in fields
                    ],
                    "No Iterations 1000",
                    "solver_timeout_progressing",
                ],
                evidence={
                    "tail": tail,
                    "reasons": ["transport_solver_iteration_limit"],
                    "high_iteration_fields": fields,
                    "iteration_limit_records": {
                        field: stalled_transport[field][-8:]
                        for field in fields
                    },
                    "last_solver_time": _last_solver_time(log_text),
                    "recommended_tool_names": [
                        "set_transport_solver_fallback",
                        "set_field_relaxation_factors",
                    ],
                    "note": "repeated non-pressure transport equations reached the linear-solver iteration limit while the run was still progressing",
                },
            ),
        )

    negative_temperature = re.search(
        r"Negative initial temperature\s+T0:\s*(" + _NUMBER + r")",
        log_text,
        flags=re.IGNORECASE,
    )
    if negative_temperature:
        value = _safe_float(negative_temperature.group(1))
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="thermophysical_negative_temperature",
                solver=solver,
                mentioned_files=["constant/thermophysicalProperties", "0/T", "system/fvSolution"],
                log_patterns=[negative_temperature.group(0)],
                evidence={
                    "temperature": value,
                    "tail": tail,
                    "suspected_stage": "thermophysical_temperature_update",
                    "recommended_tool": "summarize_residual_instability",
                    "note": "negative temperature is usually a bounded numerical symptom; inspect pressure, energy, and relaxation evidence before editing",
                },
            ),
        )

    if not signatures and "FOAM FATAL ERROR" in log_text:
        _append_signature(
            signatures,
            seen,
            FailureSignature(
                error_type="foam_fatal_error",
                solver=solver,
                log_patterns=["FOAM FATAL ERROR"],
                evidence={"tail": tail},
            )
        )

    if context_tags:
        signatures = [_attach_context_tags(signature, context_tags) for signature in signatures]
    return signatures


def analyze_log_file(log_path: str | Path, *, solver: str | None = None) -> list[FailureSignature]:
    return analyze_log_text(Path(log_path).read_text(encoding="utf-8", errors="replace"), solver=solver)


def tail_text(text: str, *, max_lines: int = 120) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def _clean_file(value: str) -> str:
    return value.strip().strip('"').replace("\\", "/")


def _is_fv_dictionary(value: str, dictionary_name: str) -> bool:
    cleaned = _clean_file(value)
    return (
        cleaned == f"system/{dictionary_name}"
        or f"/system/{dictionary_name}" in cleaned
        or f"system/{dictionary_name}/" in cleaned
        or f"/system/{dictionary_name}/" in cleaned
    )


def _dictionary_to_case_file(value: str) -> str:
    cleaned = _clean_file(value)
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in cleaned:
            return _truncate_to_case_file(cleaned, marker)
    if cleaned.startswith(("system/", "constant/", "0/")):
        return "/".join(cleaned.split("/")[:2])
    return cleaned


def _truncate_to_case_file(value: str, marker: str) -> str:
    rel = value[value.index(marker) + 1 :]
    parts = rel.split("/")
    if len(parts) >= 2:
        return "/".join(parts[:2])
    return rel


def _append_signature(signatures: list[FailureSignature], seen: set[str], signature: FailureSignature) -> None:
    key = (
        signature.error_type,
        signature.error_location or "",
        tuple(signature.mentioned_files),
        str(signature.evidence.get("entry", "")),
    )
    key_text = repr(key)
    if key_text in seen:
        return
    seen.add(key_text)
    signatures.append(signature)


def _extract_file_location(log_text: str) -> str | None:
    match = re.search(r"file:\s*([^\n]+)", log_text)
    if match:
        return _clean_file(match.group(1))
    match = re.search(r"From function.*\n.*?in file\s+([^\n]+)", log_text, flags=re.DOTALL)
    if match:
        return _clean_file(match.group(1))
    return None


def _last_read_field(log_text: str) -> str | None:
    matches = re.findall(r"Reading field\s+([A-Za-z_][A-Za-z0-9_]*)", log_text)
    return matches[-1] if matches else None


def _continuity_error_values(log_text: str) -> list[float]:
    values = []
    pattern = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
        r"\s*,\s*global\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(log_text):
        for group in match.groups():
            try:
                values.append(float(group))
            except ValueError:
                continue
    return values


def _repeated_transport_iteration_limit(log_text: str) -> dict[str, list[dict[str, object]]]:
    pattern = re.compile(
        r"Solving for\s+([A-Za-z_][\w.\-]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+([0-9]+)",
        flags=re.IGNORECASE,
    )
    time_pattern = re.compile(r"^\s*Time\s*=\s*(" + _NUMBER + r")\s*$")
    transport_fields = {
        "U",
        "k",
        "epsilon",
        "omega",
        "nuTilda",
        "R",
        "v2",
        "f",
        "e",
        "h",
        "T",
    }
    pressure_fields = {"p", "p_rgh", "pd", "rho", "pcorr"}
    current_time = None
    records: dict[str, list[dict[str, object]]] = {}
    for line in log_text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        match = pattern.search(line)
        if not match:
            continue
        raw_field = match.group(1)
        field = _canonical_solver_field(raw_field)
        if field in pressure_fields or field not in transport_fields:
            continue
        iterations = int(match.group(4))
        if iterations < 1000:
            continue
        records.setdefault(field, []).append(
            {
                "time": current_time,
                "field": raw_field,
                "initial_residual": _safe_float(match.group(2)),
                "final_residual": _safe_float(match.group(3)),
                "iterations": iterations,
            }
        )
    return {field: field_records for field, field_records in records.items() if len(field_records) >= 3}


def _canonical_solver_field(field: str) -> str:
    if re.fullmatch(r"U[xyz]", field):
        return "U"
    return field


def _negative_turbulence_bounding_before_fpe(log_text: str) -> list[dict[str, object]]:
    fpe_index = _fpe_index(log_text)
    inspected_text = log_text[:fpe_index] if fpe_index is not None else log_text
    records = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    bounding_pattern = re.compile(
        r"bounding\s+([A-Za-z_][\w.\-]*)\s*,\s*min:\s*([^\s]+)\s+max:\s*([^\s]+)\s+average:\s*([^\s]+)",
        flags=re.IGNORECASE,
    )
    for line in inspected_text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        match = bounding_pattern.search(line)
        if not match:
            continue
        field = match.group(1)
        if field.lower() not in {"epsilon", "k", "omega", "nut", "alphat"}:
            continue
        min_value = _safe_float(match.group(2))
        if min_value is None or min_value >= 0:
            continue
        records.append(
            {
                "time": current_time,
                "field": field,
                "min": min_value,
                "max": _safe_float(match.group(3)),
                "average": _safe_float(match.group(4)),
            }
        )
    return records


def _fpe_index(log_text: str) -> int | None:
    lowered = log_text.lower()
    candidates = [
        index
        for marker in ("foam::sigfpe::sighandler", "floating point exception", "[stack trace]")
        if (index := lowered.find(marker)) >= 0
    ]
    return min(candidates) if candidates else None


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _last_solver_time(log_text: str) -> float | None:
    values = []
    for match in re.finditer(r"(?m)^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$", log_text):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            continue
    return values[-1] if values else None


def _extract_valid_patch_field_types(log_text: str) -> list[str]:
    match = re.search(
        r"Valid patchField types\s*:\s*(?:\d+\s*)?\((.*?)\)\s*file:",
        log_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return []
    return [
        item.strip()
        for item in match.group(1).splitlines()
        if item.strip() and re.match(r"^[A-Za-z_][\w.\-]*(?:::[A-Za-z_][\w.\-]*)*$", item.strip())
    ]


def _split_valid_word_list(value: str) -> list[str]:
    return [
        item
        for item in re.split(r"\s+", value.strip())
        if item and re.match(r"^[A-Za-z_][\w.\-]*(?:::[A-Za-z_][\w.\-]*)*$", item)
    ]


def _strip_location_line_suffix(location: str | None) -> str | None:
    if location is None:
        return None
    return location.split(" at line ", 1)[0].strip()


def _context_physics_tags(log_text: str) -> list[str]:
    tags: set[str] = set()
    lowered = log_text.lower()
    if "selecting incompressible transport model" in lowered:
        tags.add("incompressible")
    if "selecting turbulence model type ras" in lowered:
        tags.update({"RAS", "turbulent"})
    ras_model = re.search(r"Selecting\s+RAS\s+turbulence\s+model\s+([A-Za-z0-9_]+)", log_text, flags=re.IGNORECASE)
    if ras_model:
        tags.add(ras_model.group(1))
    if "laminar" in lowered and "selecting turbulence model type" in lowered:
        tags.add("laminar")
    return sorted(tags, key=str.lower)


def _attach_context_tags(signature: FailureSignature, context_tags: list[str]) -> FailureSignature:
    merged_tags = sorted({*signature.physics_tags, *context_tags}, key=str.lower)
    evidence = dict(signature.evidence)
    evidence.setdefault("context_tags", merged_tags)
    return signature.model_copy(update={"physics_tags": merged_tags, "evidence": evidence})
