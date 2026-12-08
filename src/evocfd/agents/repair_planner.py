from __future__ import annotations

import fnmatch
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Protocol

from evocfd.contracts import FailureSignature, MCPResult, RepairPlan, ValidationFinding
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.field_dimension_contracts import (
    DIMENSION_CONTRACTS,
    DYNAMIC_PRESSURE_SOLVERS,
    KINEMATIC_PRESSURE_SOLVERS,
)
from evocfd.mcp_server.tools.field_includes import case_local_include_graph, field_local_include_graph
from evocfd.mcp_server.tools.foam_dict import find_named_block, named_blocks, primitive_entry, strip_redundant_named_block_body
from evocfd.mcp_server.tools.control_functions import inspect_control_dict_functions
from evocfd.mcp_server.tools.numerical_diagnostics import inspect_boundary_condition_health
from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS
from evocfd.skills.records import SkillRecord


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


ALLOWED_REPAIR_TOOLS = {
    "inspect_case",
    "inspect_mesh_boundary",
    "inspect_boundary_condition_health",
    "inspect_control_dict_functions",
    "sort_poly_mesh_boundary_by_start_face",
    "inspect_openfoam_dict",
    "read_openfoam_file",
    "write_openfoam_file",
    "patch_dictionary_entry",
    "patch_dictionary_block",
    "remove_control_dict_functions",
    "remove_dictionary_block",
    "remove_missing_zone_fvoptions",
    "remove_orphan_initial_field_files",
    "ensure_pressure_reference_cell",
    "normalize_control_dict_duplicate_entries",
    "normalize_fvsolution_relaxation_factors_alias",
    "normalize_rhosimplefoam_pressure_controls",
    "normalize_openfoam2406_porosity_fvoptions",
    "normalize_setfields_perfect_gas_energy",
    "normalize_turbulence_model_names",
    "normalize_const_transport_viscosity",
    "materialize_thermal_shell_initial_fields",
    "materialize_fvdom_radiation_intensity_field",
    "normalize_compressible_alphat_wall_functions",
    "normalize_acmi_turbulence_constraint_patches",
    "normalize_fvsolution_model_solver_fields",
    "normalize_boundary_field_nested_patch_bodies",
    "normalize_boundary_patch_required_values",
    "normalize_boundary_patch_type_shorthand",
    "normalize_thermo_psi_boundary_fields",
    "normalize_freestream_boundary_condition",
    "normalize_invalid_freestream_patch_types",
    "initialize_bounded_thermo_startup_fields",
    "initialize_positive_thermo_internal_energy",
    "normalize_nonwall_wall_function_patch_types",
    "normalize_turbulence_positive_initial_fields",
    "normalize_turbulence_transport_numerics",
    "apply_komega_sst_rans_template",
    "set_limit_temperature_startup_guard",
    "reconcile_perfect_gas_energy_temperature",
    "patch_boundary_field",
    "remove_boundary_patch_entry",
    "remove_boundary_patch_block",
    "reconcile_boundary_fields",
    "create_field_file",
    "find_reference_field_file",
    "copy_field_file_from_reference",
    "validate_case_static",
    "analyze_solver_log",
    "run_openfoam_utility",
    "set_solver_smoke_controls",
    "prepare_solver_continuation_from_latest_time",
    "assess_openfoam_convergence",
    "set_internal_field_from_boundary_value",
    "set_laminar_turbulence_for_compressible_smoke",
    "set_limit_velocity_startup_guard",
    "set_limited_nonorthogonal_schemes",
    "set_pressure_solver_fallback",
    "set_simple_numerical_stabilization",
    "set_field_relaxation_factors",
    "raise_field_relaxation_factors",
    "set_transport_solver_fallback",
}

POSTPROCESS_UNCONVERGED_SAFE_REPAIR_TOOLS = {
    "inspect_case",
    "inspect_mesh_boundary",
    "inspect_boundary_condition_health",
    "inspect_control_dict_functions",
    "inspect_openfoam_dict",
    "read_openfoam_file",
    "analyze_solver_log",
    "assess_openfoam_convergence",
    "prepare_solver_continuation_from_latest_time",
    "validate_case_static",
}

POSTPROCESS_UNCONVERGED_NUMERICAL_REPAIR_TOOLS = {
    "set_pressure_solver_fallback",
    "set_simple_numerical_stabilization",
    "set_field_relaxation_factors",
    "raise_field_relaxation_factors",
    "set_limited_nonorthogonal_schemes",
    "set_transport_solver_fallback",
}

POSTPROCESS_UNCONVERGED_FORCED_REPAIR_TOOLS = {
    "assess_openfoam_convergence",
    "prepare_solver_continuation_from_latest_time",
    "validate_case_static",
}

POSTPROCESS_EXPLICIT_PARAMETER_CONSISTENCY_SKILL_ID = "postprocess_solver_success_parameter_consistency_v1"

POSTPROCESS_UNCONVERGED_EXPLICIT_PARAMETER_REPAIR_TOOLS = {
    "patch_dictionary_entry",
    "patch_boundary_field",
}


def _program_coupling_evidence_enabled() -> bool:
    raw = os.environ.get("EVO_CFD_DISABLE_PROGRAM_COUPLING_EVIDENCE", "")
    return raw.strip().lower() not in {"1", "true", "yes", "on"}


def _program_coupling_summary(case_path: Path) -> dict[str, Any] | None:
    local_graph = case_local_include_graph(case_path)
    field_graph = field_local_include_graph(case_path / "0")
    examples: list[dict[str, Any]] = []

    files = local_graph.get("files") if isinstance(local_graph.get("files"), dict) else {}
    for source, deps in files.items():
        if not isinstance(deps, list):
            continue
        targets = [
            str(dep.get("resolved_relative_path") or dep.get("include"))
            for dep in deps
            if isinstance(dep, dict) and dep.get("status") in {"found", "missing"}
        ]
        if targets:
            examples.append({"source": str(source), "includes": targets[:4]})
        if len(examples) >= 6:
            break

    fields = field_graph.get("fields") if isinstance(field_graph.get("fields"), dict) else {}
    for field_name, deps in fields.items():
        if not isinstance(deps, list):
            continue
        targets = [
            str(dep.get("resolved_relative_path") or dep.get("include"))
            for dep in deps
            if isinstance(dep, dict) and dep.get("status") in {"found", "missing"}
        ]
        if targets:
            examples.append({"source": f"0/{field_name}", "includes": targets[:4], "kind": "field"})
        if len(examples) >= 8:
            break

    missing = list(local_graph.get("missing_includes") or [])
    include_files = sorted(
        {
            *[str(item) for item in (local_graph.get("include_files") or [])],
            *[str(item) for item in (field_graph.get("include_files") or [])],
        }
    )
    if not examples and not missing and not include_files:
        return None
    return {
        "schema": "program_coupling_summary.v1",
        "source_count": len(files) + len(fields),
        "include_file_count": len(include_files),
        "missing_include_count": len(missing),
        "example_edges": examples,
        "missing_includes": missing[:8],
        "guidance": [
            "Included local files are effective content of their caller.",
            "When an included file owns a failing entry, read or patch that included file instead of duplicating the entry in the caller.",
            "Use inspect_case, read_openfoam_file, or inspect_openfoam_dict for full include/macro details before risky edits.",
        ],
    }

TOOL_ARGUMENT_NAMES = {
    "inspect_case": {"case_path"},
    "inspect_mesh_boundary": {"case_path"},
    "inspect_boundary_condition_health": {"case_path"},
    "inspect_control_dict_functions": {"case_path"},
    "sort_poly_mesh_boundary_by_start_face": {"case_path"},
    "inspect_openfoam_dict": {"case_path", "relative_path"},
    "read_openfoam_file": {"case_path", "relative_path"},
    "write_openfoam_file": {"case_path", "relative_path", "content"},
    "patch_dictionary_entry": {"case_path", "relative_path", "key", "value"},
    "patch_dictionary_block": {"case_path", "relative_path", "block_name", "block_body"},
    "remove_control_dict_functions": {"case_path", "function_names", "preserve_names"},
    "remove_dictionary_block": {"case_path", "relative_path", "block_name"},
    "remove_missing_zone_fvoptions": {"case_path"},
    "remove_orphan_initial_field_files": {"case_path", "field_paths"},
    "ensure_pressure_reference_cell": {"case_path"},
    "normalize_control_dict_duplicate_entries": {"case_path"},
    "normalize_fvsolution_relaxation_factors_alias": {"case_path"},
    "normalize_openfoam2406_porosity_fvoptions": {"case_path"},
    "normalize_setfields_perfect_gas_energy": {"case_path"},
    "normalize_turbulence_model_names": {"case_path"},
    "normalize_const_transport_viscosity": {"case_path"},
    "materialize_thermal_shell_initial_fields": {"case_path"},
    "materialize_fvdom_radiation_intensity_field": {"case_path"},
    "normalize_compressible_alphat_wall_functions": {"case_path", "field_paths"},
    "normalize_acmi_turbulence_constraint_patches": {"case_path", "field_paths"},
    "normalize_fvsolution_model_solver_fields": {"case_path"},
    "normalize_boundary_field_nested_patch_bodies": {"case_path", "field_paths"},
    "normalize_boundary_patch_required_values": {"case_path", "field_paths"},
    "normalize_boundary_patch_type_shorthand": {"case_path", "field_paths"},
    "normalize_thermo_psi_boundary_fields": {"case_path"},
    "normalize_freestream_boundary_condition": {"case_path", "field_paths"},
    "normalize_invalid_freestream_patch_types": {"case_path", "field_paths"},
    "normalize_nonwall_wall_function_patch_types": {"case_path", "field_paths"},
    "normalize_turbulence_positive_initial_fields": {"case_path", "field_paths", "floor_value"},
    "normalize_turbulence_transport_numerics": {"case_path"},
    "apply_komega_sst_rans_template": {"case_path", "omega_value", "conservative_startup"},
    "set_limit_temperature_startup_guard": {"case_path", "min_temperature", "max_temperature"},
    "reconcile_perfect_gas_energy_temperature": {"case_path"},
    "initialize_bounded_thermo_startup_fields": {
        "case_path",
        "pressure_floor",
        "temperature_floor",
        "minimum_energy",
        "create_missing_energy",
    },
    "initialize_positive_thermo_internal_energy": {"case_path", "minimum_energy"},
    "patch_boundary_field": {"case_path", "field_relative_path", "patch_name", "patch_body"},
    "remove_boundary_patch_entry": {"case_path", "field_relative_path", "patch_name", "entry_name"},
    "remove_boundary_patch_block": {"case_path", "field_relative_path", "patch_name"},
    "reconcile_boundary_fields": {"case_path", "field_paths", "apply_missing"},
    "create_field_file": {
        "case_path",
        "field_name",
        "foam_class",
        "dimensions",
        "internal_field",
        "boundary_field",
        "location",
        "overwrite",
    },
    "find_reference_field_file": {"case_path", "field_name", "source_case_path"},
    "copy_field_file_from_reference": {"case_path", "reference_file", "target_relative_path"},
    "validate_case_static": {"case_path"},
    "analyze_solver_log": {"log_path"},
    "run_openfoam_utility": {"case_path", "utility", "backend", "timeout_seconds", "log_suffix"},
    "assess_openfoam_convergence": {"case_path", "log_path", "residual_threshold", "output_relative_path"},
    "set_solver_smoke_controls": {
        "case_path",
        "end_time",
        "write_interval",
        "delta_t",
        "max_co",
        "max_delta_t",
        "max_steps",
        "start_time",
        "reset_start_from",
    },
    "prepare_solver_continuation_from_latest_time": {
        "case_path",
        "end_time",
        "additional_time",
        "write_interval",
        "residual_threshold",
    },
    "set_internal_field_from_boundary_value": {
        "case_path",
        "field_name",
        "patch_name",
        "value_key",
    },
    "set_laminar_turbulence_for_compressible_smoke": {"case_path"},
    "set_limit_velocity_startup_guard": {"case_path", "max_velocity"},
    "set_limited_nonorthogonal_schemes": {
        "case_path",
        "limiter",
        "upwind_velocity",
        "upwind_turbulence",
        "upwind_compressible",
    },
    "set_pressure_solver_fallback": {"case_path", "include_dilu_pressure", "matrix_type"},
    "set_simple_numerical_stabilization": {
        "case_path",
        "p_relaxation",
        "equation_relaxation",
        "n_non_orthogonal_correctors",
    },
    "set_field_relaxation_factors": {
        "case_path",
        "field_relaxations",
        "equation_relaxations",
        "mirror_blocks",
    },
    "raise_field_relaxation_factors": {
        "case_path",
        "field_relaxations",
        "equation_relaxations",
        "mirror_blocks",
    },
    "set_transport_solver_fallback": {
        "case_path",
        "fields",
        "tolerance",
        "rel_tol",
    },
}


SYSTEM_PROMPT = """You are the EvoCFD repair planning agent.
You receive an OpenFOAM runtime evidence packet, a primary retrieved CFD skill, optional companion skills, and the available MCP tools for this skill context.
Return only JSON matching:
{
  "diagnosis": "short failure mechanism",
  "use_skill": true,
  "request_base_guideline_ids": ["optional base guideline ids needed before planning"],
  "modifications": [
    {"tool_name": "MCP tool name", "arguments": {"case_path": "${case_path}", "...": "..."}}
  ],
  "warnings": ["uncertainties or required fallback"]
}
Rules:
- Use only MCP tools allowed by the primary skill or companion skills' mcp.yaml/policy.
- Base every edit on observable evidence in runtime_evidence_packet: failure signatures, log tail, current files, static validation, and tool catalog.
- Treat runtime_evidence_packet.case_intent_evidence as read-only user evidence. An explicit physical value with interpretable units may justify a matching field repair, but do not reinterpret pressure drops, numerical limits, solver tolerances, or unrelated model parameters as operating pressure. Preserve consistency between a repaired internal field and explicit fixedValue boundaries of the same field.
- Review base_guideline_catalog as program-filtered optional corrective guideline titles only. It is not case-specific proof, does not expose the repair recipe yet, and does not expand the allowed tool set.
- If base_guideline_catalog has matched_evidence for the current error type, log pattern, file, or target entry and your plan would edit a covered file/entry, first return request_base_guideline_ids with no modifications. You will receive only those guideline details in a second turn.
- For numerical instability, floating point exception, NaN, continuity blow-up, or repeated field bounding, request the most relevant numerical base guideline details before planning when any matched numerical guideline is present. Request at most three, preferring the most specific match.
- After selected base guideline details are provided, use them as decision guidance only. They do not prove the cause, do not authorize tools outside the allowed MCP set, and are not a fixed operation script.
- Do not apply a base guideline unless current runtime evidence justifies it.
- If runtime_evidence_packet.repair_memory is present, use it to compare the current failure with previous attempts. Preserve useful changes, avoid repeating ineffective edits, and rollback or narrowly repair regressions marked by the workflow.
- Current file evidence has priority over repair_memory, postprocess history, and prior diagnoses. Never claim that a current file/entry has a value unless that value appears in runtime_evidence_packet.relevant_case_files, static validation, a current read/inspect result, or the current log. Before proposing patch_boundary_field or patch_dictionary_entry for an existing entry, compare the proposed target with the current file snapshot; if the current entry already has the proposed value, do not emit that patch.
- If runtime_evidence_packet.repair_resubmission_feedback is present, the previous repair submission failed before the next solver run. Use the listed failed tool diagnostics to submit a different concrete edit plan, not the same plan again.
- If runtime_evidence_packet.postprocess_quality_feedback is present, the solver already ran but requested physical reference quantities did not match. First inspect postprocess_quality_feedback.convergence_assessment and postprocess_quality_feedback.history, then make an explicit diagnosis choice in the diagnosis text: (a) continue_to_convergence when residual/continuity trends suggest the setup is plausible but under-run, using assess_openfoam_convergence or prepare_solver_continuation_from_latest_time; (b) physical_setup_repair when reference mismatch is better explained by boundary conditions, normalization constants, turbulence/RANS model, wall treatment, mesh resolution, or user/reference evidence; or (c) numerical_stabilization when logs, continuity blow-up, solver iterations, field bounds, repair_memory, or residuals plateauing near the strict threshold indicate a numerical convergence floor, using bounded solver-control tools before extending time. If history shows RMSE/mean_abs_relative_error decreasing after continuation/stabilization and convergence is not strict, continue or stabilize further instead of changing turbulence model, wall treatment, mesh, or physical boundary conditions. If pressure or transport residuals plateau near the threshold with diminishing improvement, prefer pressure solver fallback, relaxation, limited schemes, or transport solver fallback plus continuation over indefinite continuation. Only switch to physical_setup_repair when convergence is strict enough or the postprocess error has plateaued/regressed despite adequate convergence evidence. Do not treat not_converged alone as proof that only continuation is allowed, and do not make physical edits unless the current evidence supports the physical mechanism. If postprocess history shows an ineffective edit was already rolled back and current files already match the intended rollback state, do not replay that rollback; choose a different evidence-backed mechanism or return no modifications with a warning. If no local file evidence supports a concrete repair, return no modifications with a warning.
- If runtime_evidence_packet.solver_convergence_feedback is present without postprocess_quality_feedback, the solver completed but the residual convergence gate did not accept the result. Use solver_convergence_feedback.convergence_assessment and external_numerical_stability_evidence to choose continue_to_convergence for a stable under-run, or numerical_stabilization for pressure/transport iteration stress, continuity growth, residual rebound, or a convergence floor. Do not stop merely because there is no deterministic numerical action; if the evidence is still improving and stable, continue from latestTime.
- raise_field_relaxation_factors requires at least one non-empty field_relaxations or equation_relaxations map. For stable but over-damped SIMPLE convergence, use concrete bounded targets such as field_relaxations {"p": 0.4} and equation_relaxations {"U": 0.4, "nuTilda": 0.7}; the tool raises only existing lower entries and does not lower higher ones.
- For continue_to_convergence decisions, use prepare_solver_continuation_from_latest_time to extend runtime from the latest available time. Do not use patch_dictionary_entry to edit startFrom, startTime, endTime, stopAt, writeInterval, maxCo, maxDeltaT, or deltaT for continuation. Only use direct controlDict patches for non-continuation structural repairs with specific file evidence.
- If a previous postprocess/setup repair activated SpalartAllmaras by setting nonzero nuTilda and the next simpleFoam run remains progressing but repeatedly reports `Solving for nuTilda ... No Iterations 1000`, diagnose numerical_stabilization for the nuTilda transport equation. Prefer set_transport_solver_fallback scoped to `fields=["nuTilda"]`, optionally lower only the nuTilda equation relaxation, validate, then continue from the latest written time. Do not undo the nonzero nuTilda seed or change physical boundary conditions for this symptom.
- If runtime_evidence_packet.program_coupling_evidence shows local include coupling, treat the included file as part of the caller's effective content. Read or patch the included file that actually owns the failing entry instead of duplicating or overriding it in the caller.
- If runtime_evidence_packet.solver_family_guidance is present, use it to avoid one-entry-at-a-time repairs that simply expose the next required OpenFOAM entry.
- Treat companion skills as supporting guidance only. Prefer the primary skill when it fits, but use companion constraints when they are more specific to the observed files, fields, entries, solver, or mesh feature.
- Some companion skills may be marked context_only_preventive. Do not treat their required error type as already present; use them to avoid known follow-up failures when their file, solver, field, or mesh conditions match the current edit.
- Use the exact MCP argument names.
- read_openfoam_file/write_openfoam_file/inspect_openfoam_dict require relative_path.
- patch_dictionary_block requires relative_path, block_name, and block_body as OpenFOAM text.
- patch_dictionary_entry requires relative_path, key, and value.
- remove_control_dict_functions removes selected optional functionObjects from system/controlDict; use it only when a deterministic static/post-processing repair skill or direct current evidence identifies the affected optional block.
- remove_dictionary_block requires relative_path and block_name; use it for narrow removal of one existing dictionary sub-block when logs identify that block as unsafe for smoke execution.
- remove_missing_zone_fvoptions removes all system/fvOptions blocks that select cellZones absent from the mesh; prefer it over removing one fvOptions block at a time when static validation reports fvoptions_missing_cell_zone.
- normalize_boundary_field_nested_patch_bodies flattens anonymous nested dictionaries inside existing 0/* boundaryField patch bodies; prefer it over per-patch patch_boundary_field when static validation reports boundary_field_anonymous_nested_patch_body.
- patch_boundary_field requires field_relative_path, patch_name, and patch_body as OpenFOAM text.
- remove_boundary_patch_entry requires field_relative_path, patch_name, and entry_name; use it for narrow removal of invalid patch entries.
- remove_boundary_patch_block requires field_relative_path and patch_name; use it to remove a duplicate explicit patch block when an included field-local file already defines that patch.
- sort_poly_mesh_boundary_by_start_face requires only case_path; use it when static validation or runtime logs show constant/polyMesh/boundary patch blocks are not ordered by startFace.
- create_field_file requires field_name, foam_class, dimensions, internal_field, and boundary_field.
- For missing physical field files, prefer find_reference_field_file and copy_field_file_from_reference only when reference_field_evidence has source_file or source_case_path. If no reference source is available, do not chain copy_field_file_from_reference with a placeholder; create the missing field conservatively when dimensions and boundary coverage are known.
- When using create_field_file, inspect or use mesh boundary evidence first, include every known mesh patch when possible, and always follow it with reconcile_boundary_fields using apply_missing true.
- Do not use shell commands.
- Do not hand-write protected mesh files. The only allowed mesh edit here is sort_poly_mesh_boundary_by_start_face, which preserves patch contents and only reorders boundary patch blocks.
- For missing finite-area faMesh/faceLabels, use run_openfoam_utility with utility makeFaMesh. Do not hand-write faceLabels.
- The skill is guidance, not a fixed script. Adapt edits to the current case files.
- Prefer inspect/read tools before a risky edit if relevant file content is missing.
- Keep modifications minimal and local to the failure.
- Do not use write_openfoam_file to rewrite an existing OpenFOAM dictionary or field file by default. Use write_openfoam_file only for missing files. For existing files, patch only the necessary entry, block, field patch, or included file.
- If patch tools cannot express the repair because the existing file is structurally corrupted or unreadable, you may request a controlled whole-file rewrite by adding allow_existing_file_rewrite=true and rewrite_justification to the write_openfoam_file arguments. This is a high-risk fallback, not a normal repair path.
- When repairing system/fvSolution/solvers, use current 0/* field files, existing solvers block content, and SIMPLE/PIMPLE/PISO residualControl evidence to patch all missing required solver entries in one solvers block update, not only the first field mentioned in the log.
- If residualControl contains regex groups such as "(k|epsilon|omega|f|v2)" or the 0/ directory contains turbulence fields, include solver entries for those existing fields in the same update. Do not wait for OpenFOAM to fail on k after epsilon.
- For broad runtime failures such as floating_point_exception, NaN, or progressing timeouts, do not guess physical values. Prefer diagnostic inspection or return no edit with a warning when the evidence does not justify a bounded change.
- Treat external_repair_evidence.numerical_stability_diagnostic.recommended_mcp_actions as candidate guidance, not fixed commands. Re-check the current runtime evidence before using any action. Numerical stabilization choices such as relaxation factors, limited schemes, pressure solver fallback, or transient ddt changes must not be replayed mechanically; use them only when the current files and logs prove the same mechanism. set_internal_field_from_boundary_value is the narrow deterministic exception when direct startup-field evidence is present.
- set_internal_field_from_boundary_value is only for direct startup-field evidence: an existing non-zero patch value on the same 0/<field> should be copied into internalField. Do not invent values.
- For phase_mean_velocity_zero_alpha_risk in 0/U, repair only the named outletPhaseMeanVelocity patch when static validation proves the referenced alpha field is uniformly zero. A safe smoke-test repair is to replace that patch with zeroGradient using patch_boundary_field; do not apply this to ordinary outlet/inletOutlet patches or nonzero alpha cases.
- Include validate_case_static as the last step unless it is already present.
"""

NO_SKILL_SYSTEM_PROMPT = """You are the EvoCFD repair planning agent.
No reusable skill was accepted for this failure. You must diagnose the OpenFOAM error from observable evidence and plan a conservative repair using MCP tools.
Return only JSON matching:
{
  "diagnosis": "short failure mechanism",
  "use_skill": false,
  "request_base_guideline_ids": ["optional base guideline ids needed before planning"],
  "modifications": [
    {"tool_name": "MCP tool name", "arguments": {"case_path": "${case_path}", "...": "..."}}
  ],
  "warnings": ["uncertainties or required fallback"]
}
Rules:
- Use only the allowed MCP tools.
- Base every edit on observable evidence in runtime_evidence_packet: failure signatures, log tail, current files, static validation, and tool catalog.
- Treat runtime_evidence_packet.case_intent_evidence as read-only user evidence. An explicit physical value with interpretable units may justify a matching field repair, but do not reinterpret pressure drops, numerical limits, solver tolerances, or unrelated model parameters as operating pressure. Preserve consistency between a repaired internal field and explicit fixedValue boundaries of the same field.
- Review base_guideline_catalog as program-filtered optional corrective guideline titles only. It is not case-specific proof, does not expose the repair recipe yet, and does not expand the allowed tool set.
- If base_guideline_catalog has matched_evidence for the current error type, log pattern, file, or target entry and your plan would edit a covered file/entry, first return request_base_guideline_ids with no modifications. You will receive only those guideline details in a second turn.
- For numerical instability, floating point exception, NaN, continuity blow-up, or repeated field bounding, request the most relevant numerical base guideline details before planning when any matched numerical guideline is present. Request at most three, preferring the most specific match.
- After selected base guideline details are provided, use them as decision guidance only. They do not prove the cause, do not authorize tools outside the allowed MCP set, and are not a fixed operation script.
- Do not apply a base guideline unless current runtime evidence justifies it.
- If runtime_evidence_packet.repair_memory is present, use it to compare the current failure with previous attempts. Preserve useful changes, avoid repeating ineffective edits, and rollback or narrowly repair regressions marked by the workflow.
- Current file evidence has priority over repair_memory, postprocess history, and prior diagnoses. Never claim that a current file/entry has a value unless that value appears in runtime_evidence_packet.relevant_case_files, static validation, a current read/inspect result, or the current log. Before proposing patch_boundary_field or patch_dictionary_entry for an existing entry, compare the proposed target with the current file snapshot; if the current entry already has the proposed value, do not emit that patch.
- If runtime_evidence_packet.repair_resubmission_feedback is present, the previous repair submission failed before the next solver run. Use the listed failed tool diagnostics to submit a different concrete edit plan, not the same plan again.
- If runtime_evidence_packet.postprocess_quality_feedback is present, the solver already ran but requested physical reference quantities did not match. First inspect postprocess_quality_feedback.convergence_assessment and postprocess_quality_feedback.history, then make an explicit diagnosis choice in the diagnosis text: (a) continue_to_convergence when residual/continuity trends suggest the setup is plausible but under-run, using assess_openfoam_convergence or prepare_solver_continuation_from_latest_time; (b) physical_setup_repair when reference mismatch is better explained by boundary conditions, normalization constants, turbulence/RANS model, wall treatment, mesh resolution, or user/reference evidence; or (c) numerical_stabilization when logs, continuity blow-up, solver iterations, field bounds, repair_memory, or residuals plateauing near the strict threshold indicate a numerical convergence floor, using bounded solver-control tools before extending time. If history shows RMSE/mean_abs_relative_error decreasing after continuation/stabilization and convergence is not strict, continue or stabilize further instead of changing turbulence model, wall treatment, mesh, or physical boundary conditions. If pressure or transport residuals plateau near the threshold with diminishing improvement, prefer pressure solver fallback, relaxation, limited schemes, or transport solver fallback plus continuation over indefinite continuation. Only switch to physical_setup_repair when convergence is strict enough or the postprocess error has plateaued/regressed despite adequate convergence evidence. Do not treat not_converged alone as proof that only continuation is allowed, and do not make physical edits unless the current evidence supports the physical mechanism. If postprocess history shows an ineffective edit was already rolled back and current files already match the intended rollback state, do not replay that rollback; choose a different evidence-backed mechanism or return no modifications with a warning. If no local file evidence supports a concrete repair, return no modifications with a warning.
- If runtime_evidence_packet.solver_convergence_feedback is present without postprocess_quality_feedback, the solver completed but the residual convergence gate did not accept the result. Use solver_convergence_feedback.convergence_assessment and external_numerical_stability_evidence to choose continue_to_convergence for a stable under-run, or numerical_stabilization for pressure/transport iteration stress, continuity growth, residual rebound, or a convergence floor. Do not stop merely because there is no deterministic numerical action; if the evidence is still improving and stable, continue from latestTime.
- raise_field_relaxation_factors requires at least one non-empty field_relaxations or equation_relaxations map. For stable but over-damped SIMPLE convergence, use concrete bounded targets such as field_relaxations {"p": 0.4} and equation_relaxations {"U": 0.4, "nuTilda": 0.7}; the tool raises only existing lower entries and does not lower higher ones.
- For continue_to_convergence decisions, use prepare_solver_continuation_from_latest_time to extend runtime from the latest available time. Do not use patch_dictionary_entry to edit startFrom, startTime, endTime, stopAt, writeInterval, maxCo, maxDeltaT, or deltaT for continuation. Only use direct controlDict patches for non-continuation structural repairs with specific file evidence.
- If a previous postprocess/setup repair activated SpalartAllmaras by setting nonzero nuTilda and the next simpleFoam run remains progressing but repeatedly reports `Solving for nuTilda ... No Iterations 1000`, diagnose numerical_stabilization for the nuTilda transport equation. Prefer set_transport_solver_fallback scoped to `fields=["nuTilda"]`, optionally lower only the nuTilda equation relaxation, validate, then continue from the latest written time. Do not undo the nonzero nuTilda seed or change physical boundary conditions for this symptom.
- If runtime_evidence_packet.program_coupling_evidence shows local include coupling, treat the included file as part of the caller's effective content. Read or patch the included file that actually owns the failing entry instead of duplicating or overriding it in the caller.
- If runtime_evidence_packet.solver_family_guidance is present, use it to avoid one-entry-at-a-time repairs that simply expose the next required OpenFOAM entry.
- Use the exact MCP argument names.
- read_openfoam_file/write_openfoam_file/inspect_openfoam_dict require relative_path.
- patch_dictionary_block requires relative_path, block_name, and block_body as OpenFOAM text.
- patch_dictionary_entry requires relative_path, key, and value.
- remove_control_dict_functions removes selected optional functionObjects from system/controlDict; use it only when a deterministic static/post-processing repair skill or direct current evidence identifies the affected optional block.
- remove_dictionary_block requires relative_path and block_name; use it for narrow removal of one existing dictionary sub-block when logs identify that block as unsafe for smoke execution.
- remove_missing_zone_fvoptions removes all system/fvOptions blocks that select cellZones absent from the mesh; prefer it over removing one fvOptions block at a time when static validation reports fvoptions_missing_cell_zone.
- normalize_boundary_field_nested_patch_bodies flattens anonymous nested dictionaries inside existing 0/* boundaryField patch bodies; prefer it over per-patch patch_boundary_field when static validation reports boundary_field_anonymous_nested_patch_body.
- patch_boundary_field requires field_relative_path, patch_name, and patch_body as OpenFOAM text.
- remove_boundary_patch_entry requires field_relative_path, patch_name, and entry_name; use it for narrow removal of invalid patch entries.
- remove_boundary_patch_block requires field_relative_path and patch_name; use it to remove a duplicate explicit patch block when an included field-local file already defines that patch.
- sort_poly_mesh_boundary_by_start_face requires only case_path; use it when static validation or runtime logs show constant/polyMesh/boundary patch blocks are not ordered by startFace.
- create_field_file requires field_name, foam_class, dimensions, internal_field, and boundary_field.
- For missing physical field files, prefer find_reference_field_file and copy_field_file_from_reference only when reference_field_evidence has source_file or source_case_path. If no reference source is available, do not chain copy_field_file_from_reference with a placeholder; create the missing field conservatively when dimensions and boundary coverage are known. Do not guess compressible U, p, T, or e values.
- When using create_field_file, inspect or use mesh boundary evidence first, include every known mesh patch when possible, and always follow it with reconcile_boundary_fields using apply_missing true.
- Do not use shell commands.
- Do not hand-write protected mesh files. The only allowed mesh edit here is sort_poly_mesh_boundary_by_start_face, which preserves patch contents and only reorders boundary patch blocks.
- For missing finite-area faMesh/faceLabels, use run_openfoam_utility with utility makeFaMesh. Do not hand-write faceLabels.
- Prefer the smallest local repair that lets OpenFOAM run again.
- Do not use write_openfoam_file to rewrite an existing OpenFOAM dictionary or field file by default. Use write_openfoam_file only for missing files. For existing files, patch only the necessary entry, block, field patch, or included file.
- In no-skill runs with active static validation, if static validation proves an existing dictionary is structurally inconsistent and patch tools cannot express a complete valid repair, you may request a controlled whole-file rewrite by adding rewrite_justification to the write_openfoam_file arguments. Use this fallback especially for constant/thermophysicalProperties duplicate or incomplete thermoType repairs when a full, current-file-consistent replacement is safer than repeated partial patches.
- Controlled whole-file rewrite is still a high-risk fallback, not a normal repair path. Preserve current physical coefficients, current solver family, and current mesh/field compatibility evidence; do not invent new physics while rewriting.
- Use the mesh boundary file and existing 0/* fields when reconstructing missing field files.
- When repairing system/fvSolution/solvers, use current 0/* field files, existing solvers block content, and SIMPLE/PIMPLE/PISO residualControl evidence to patch all missing required solver entries in one solvers block update, not only the first field mentioned in the log.
- If residualControl contains regex groups such as "(k|epsilon|omega|f|v2)" or the 0/ directory contains turbulence fields, include solver entries for those existing fields in the same update. Do not wait for OpenFOAM to fail on k after epsilon.
- For broad runtime failures such as floating_point_exception, NaN, or progressing timeouts, do not invent stable physical values, turbulence constants, thermophysical coefficients, or discretization schemes. Inspect first, then edit only if the current files make the repair mechanically justified.
- Treat external_repair_evidence.numerical_stability_diagnostic.recommended_mcp_actions as candidate guidance, not fixed commands. Re-check the current runtime evidence before using any action. Numerical stabilization choices such as relaxation factors, limited schemes, pressure solver fallback, or transient ddt changes must not be replayed mechanically; use them only when the current files and logs prove the same mechanism. set_internal_field_from_boundary_value is the narrow deterministic exception when direct startup-field evidence is present.
- set_internal_field_from_boundary_value is only for direct startup-field evidence: an existing non-zero patch value on the same 0/<field> should be copied into internalField. Do not invent values.
- For phase_mean_velocity_zero_alpha_risk in 0/U, repair only the named outletPhaseMeanVelocity patch when static validation proves the referenced alpha field is uniformly zero. A safe smoke-test repair is to replace that patch with zeroGradient using patch_boundary_field; do not apply this to ordinary outlet/inletOutlet patches or nonzero alpha cases.
- If the evidence is insufficient for a safe local repair, return an empty modifications list and explain the missing evidence in warnings.
- Include validate_case_static as the last step unless it is already present.
"""


class RepairLLMPlanner:
    def __init__(self, client: JsonChatClient) -> None:
        self.client = client
        self.last_evidence_packet: dict[str, Any] | None = None

    def plan(
        self,
        *,
        case_path: str,
        signature: FailureSignature,
        skill_record: SkillRecord,
        companion_skill_records: list[SkillRecord] | None = None,
        companion_skill_context_roles: dict[str, str] | None = None,
        base_guideline_records: list[SkillRecord] | None = None,
        execution_artifacts: dict[str, Any] | None = None,
        analysis_results: list[MCPResult] | None = None,
        static_validation: MCPResult | None = None,
    ) -> RepairPlan:
        companion_skill_records = companion_skill_records or []
        companion_skill_context_roles = companion_skill_context_roles or {}
        base_guideline_records = base_guideline_records or []
        tool_context_records = [
            skill_record,
            *[
                record
                for record in companion_skill_records
                if companion_skill_context_roles.get(str(record.metadata.get("skill_id"))) != "context_only_preventive"
            ],
        ]
        allowed_tools = set().union(*(_allowed_tools(record) for record in tool_context_records))
        evidence_packet = build_runtime_repair_evidence_packet(
            case_path=Path(case_path),
            signatures=[signature],
            allowed_tools=allowed_tools,
            execution_artifacts=execution_artifacts,
            analysis_results=analysis_results,
            static_validation=static_validation,
            skill_record=skill_record,
            companion_skill_records=companion_skill_records,
            companion_skill_context_roles=companion_skill_context_roles,
        )
        skill_id = str(skill_record.metadata.get("skill_id") or "")
        allowed_tools = _postprocess_unconverged_guarded_allowed_tools(
            allowed_tools,
            evidence_packet,
            skill_id=skill_id,
        )
        matched_base_guideline_records = _match_base_guideline_records(
            base_guideline_records,
            signatures=[signature],
            evidence_packet=evidence_packet,
        )
        if matched_base_guideline_records:
            evidence_packet["program_matched_base_guideline_ids"] = [
                str(record.metadata.get("skill_id")) for record in matched_base_guideline_records
            ]
        _annotate_postprocess_unconverged_tool_guard(evidence_packet, allowed_tools)
        self.last_evidence_packet = evidence_packet
        companion_ids = [str(record.metadata.get("skill_id")) for record in companion_skill_records]
        payload = {
            "case_path_placeholder": "${case_path}",
            "failure_signature": signature.model_dump(mode="json"),
            "runtime_evidence_packet": evidence_packet,
            "skill_context": {
                "primary_skill_id": skill_id,
                "companion_skill_ids": companion_ids,
            },
            "skill": _skill_payload(skill_record),
            "companion_skills": [
                _skill_payload(
                    record,
                    context_role=companion_skill_context_roles.get(
                        str(record.metadata.get("skill_id")),
                        "accepted_companion",
                    ),
                )
                for record in companion_skill_records
            ],
            "base_guideline_catalog": _base_guideline_catalog(matched_base_guideline_records),
            "allowed_tools": sorted(allowed_tools),
            "relevant_case_files": evidence_packet["relevant_case_files"],
        }
        raw = _chat_with_optional_base_guidelines(
            self.client,
            system_prompt=SYSTEM_PROMPT,
            payload=payload,
            base_guideline_records=base_guideline_records,
        )
        validation_allowed_tools = allowed_tools if bool(raw.get("use_skill", True)) else ALLOWED_REPAIR_TOOLS
        return _validate_plan(
            raw,
            allowed_tools=validation_allowed_tools,
            skill_id=skill_id,
            supporting_skill_ids=companion_ids,
            strategy="skill_guided_llm_repair",
            evidence_packet=evidence_packet,
        )

    def plan_without_skill(
        self,
        *,
        case_path: str,
        signatures: list[FailureSignature],
        base_guideline_records: list[SkillRecord] | None = None,
        execution_artifacts: dict[str, Any] | None = None,
        analysis_results: list[MCPResult] | None = None,
        static_validation: MCPResult | None = None,
    ) -> RepairPlan:
        allowed_tools = ALLOWED_REPAIR_TOOLS
        base_guideline_records = base_guideline_records or []
        evidence_packet = build_runtime_repair_evidence_packet(
            case_path=Path(case_path),
            signatures=signatures,
            allowed_tools=allowed_tools,
            execution_artifacts=execution_artifacts,
            analysis_results=analysis_results,
            static_validation=static_validation,
        )
        allowed_tools = _postprocess_unconverged_guarded_allowed_tools(allowed_tools, evidence_packet)
        matched_base_guideline_records = _match_base_guideline_records(
            base_guideline_records,
            signatures=signatures,
            evidence_packet=evidence_packet,
        )
        if matched_base_guideline_records:
            evidence_packet["program_matched_base_guideline_ids"] = [
                str(record.metadata.get("skill_id")) for record in matched_base_guideline_records
            ]
        _annotate_postprocess_unconverged_tool_guard(evidence_packet, allowed_tools)
        self.last_evidence_packet = evidence_packet
        payload = {
            "case_path_placeholder": "${case_path}",
            "failure_signatures": [signature.model_dump(mode="json") for signature in signatures],
            "runtime_evidence_packet": evidence_packet,
            "base_guideline_catalog": _base_guideline_catalog(matched_base_guideline_records),
            "allowed_tools": sorted(allowed_tools),
            "relevant_case_files": evidence_packet["relevant_case_files"],
        }
        raw = _chat_with_optional_base_guidelines(
            self.client,
            system_prompt=NO_SKILL_SYSTEM_PROMPT,
            payload=payload,
            base_guideline_records=base_guideline_records,
        )
        return _validate_plan(
            raw,
            allowed_tools=allowed_tools,
            skill_id=None,
            strategy="no_skill_llm_repair",
            evidence_packet=evidence_packet,
        )


def _allowed_tools(skill_record: SkillRecord) -> set[str]:
    allowed = set(skill_record.mcp.get("allowed_tools", [])) | set(skill_record.policy.get("allowed_tools", []))
    if not allowed:
        allowed = ALLOWED_REPAIR_TOOLS
    allowed.add("validate_case_static")
    return {tool for tool in allowed if tool in ALLOWED_REPAIR_TOOLS}


def _postprocess_unconverged_guarded_allowed_tools(
    allowed_tools: set[str],
    evidence_packet: dict[str, Any] | None,
    *,
    skill_id: str | None = None,
) -> set[str]:
    allowed = set(allowed_tools)
    if not _postprocess_unconverged_tool_guard_active(evidence_packet):
        return allowed
    guarded = (
        allowed
        & (POSTPROCESS_UNCONVERGED_SAFE_REPAIR_TOOLS | POSTPROCESS_UNCONVERGED_NUMERICAL_REPAIR_TOOLS)
    ) | POSTPROCESS_UNCONVERGED_FORCED_REPAIR_TOOLS
    if _postprocess_explicit_parameter_consistency_guard_exception(skill_id, evidence_packet):
        guarded |= allowed & POSTPROCESS_UNCONVERGED_EXPLICIT_PARAMETER_REPAIR_TOOLS
    return {tool for tool in guarded if tool in ALLOWED_REPAIR_TOOLS}


def _annotate_postprocess_unconverged_tool_guard(
    evidence_packet: dict[str, Any],
    allowed_tools: set[str],
) -> None:
    if not _postprocess_unconverged_tool_guard_active(evidence_packet):
        return
    feedback = evidence_packet.get("postprocess_quality_feedback")
    convergence = feedback.get("convergence_assessment") if isinstance(feedback, dict) else {}
    explicit_parameter_patch_allowed = bool(
        {"patch_dictionary_entry", "patch_boundary_field"} & set(allowed_tools)
    )
    evidence_packet["available_mcp_tools"] = _tool_catalog(allowed_tools)
    evidence_packet["program_tool_guard"] = {
        "type": "postprocess_unconverged_safe_continuation_guard",
        "reason": (
            (
                "postprocess feedback is available and residual convergence is not strict; however explicit "
                "case-intent/reference parameter inconsistencies may be repaired with bounded dictionary or "
                "boundary patches before rerunning the solver"
            )
            if explicit_parameter_patch_allowed
            else (
                "postprocess feedback is available, but residual convergence is not strict enough for physical "
                "setup edits in this repair turn; only inspection, latest-time continuation, and bounded numerical "
                "solver-control repairs are allowed"
            )
        ),
        "convergence_status": convergence.get("status") if isinstance(convergence, dict) else None,
        "recommended_action": convergence.get("recommended_action") if isinstance(convergence, dict) else None,
        "allowed_tools": sorted(allowed_tools),
    }


def _postprocess_unconverged_tool_guard_active(evidence_packet: dict[str, Any] | None) -> bool:
    if not isinstance(evidence_packet, dict):
        return False
    feedback = evidence_packet.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return False
    convergence = feedback.get("convergence_assessment")
    if not isinstance(convergence, dict):
        return False
    status = str(convergence.get("status") or "").strip().lower()
    if not status or status == "converged":
        return False
    if _postprocess_quality_plateau_with_near_gate_residuals(evidence_packet):
        return False
    recommended = str(convergence.get("recommended_action") or "").strip().lower()
    if (
        recommended
        and "physical_repair" not in recommended
        and "continue" not in recommended
        and "numerical" not in recommended
        and "stabiliz" not in recommended
    ):
        return False
    return True


def _postprocess_explicit_parameter_consistency_guard_exception(
    skill_id: str | None,
    evidence_packet: dict[str, Any] | None,
) -> bool:
    if skill_id != POSTPROCESS_EXPLICIT_PARAMETER_CONSISTENCY_SKILL_ID:
        return False
    if not isinstance(evidence_packet, dict):
        return False
    feedback = evidence_packet.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return False
    text = json.dumps(evidence_packet, ensure_ascii=False, default=str).lower()
    explicit_markers = ("case_intent", "input_description", "explicit", "reference")
    parameter_markers = ("nutilda", "spalartallmaras", "u_inf", "boundaryfield", "freestream")
    return any(marker in text for marker in explicit_markers) and any(
        marker in text for marker in parameter_markers
    )


def _postprocess_quality_plateau_with_near_gate_residuals(evidence_packet: dict[str, Any]) -> bool:
    feedback = evidence_packet.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return False
    convergence = feedback.get("convergence_assessment")
    if not isinstance(convergence, dict):
        return False
    threshold = _as_float(convergence.get("residual_threshold")) or 1e-6
    max_initial = _as_float(convergence.get("max_latest_initial_residual"))
    if max_initial is None or max_initial > max(1e-4, threshold * 20.0):
        return False

    values: list[float] = []
    for item in _postprocess_history_from_evidence(evidence_packet):
        series = item.get("series")
        if not isinstance(series, list) or not series:
            continue
        first_series = series[0]
        if not isinstance(first_series, dict):
            continue
        value = _as_float(first_series.get("mean_abs_relative_error"))
        if value is not None:
            values.append(value)
    if len(values) < 3:
        return False
    recent = values[-3:]
    latest = recent[-1]
    previous_best = min(recent[:-1])
    if latest >= previous_best:
        return True
    total_drop = recent[0] - latest
    relative_drop = total_drop / max(abs(recent[0]), 1e-12)
    return relative_drop < 0.02


def _chat_with_optional_base_guidelines(
    client: JsonChatClient,
    *,
    system_prompt: str,
    payload: dict[str, Any],
    base_guideline_records: list[SkillRecord],
) -> dict[str, Any]:
    raw = client.chat_json(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.0,
    )
    requested_ids = _requested_base_guideline_ids(raw, base_guideline_records)
    if not requested_ids:
        return raw
    selected = [
        record
        for record in base_guideline_records
        if str(record.metadata.get("skill_id")) in requested_ids
    ]
    detail_payload = {
        **payload,
        "base_guideline_request": {
            "requested_ids": requested_ids,
            "request_reason": raw.get("request_reason") or raw.get("diagnosis"),
            "instruction": "Use these selected base guideline details as decision guidance only where current runtime evidence supports them. They are not case-specific proof, do not expand the allowed tool set, and are not a fixed operation script. Then return the final repair plan JSON.",
        },
        "base_guidelines": [
            _skill_payload(record, context_role="base_guideline_selected")
            for record in selected
        ],
    }
    final = client.chat_json(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(detail_payload, ensure_ascii=False)},
        ],
        temperature=0.0,
    )
    if isinstance(final, dict):
        usage = final.get("skill_usage")
        final["skill_usage"] = {
            **(usage if isinstance(usage, dict) else {}),
            "requested_base_guideline_ids": requested_ids,
        }
    return final


def _requested_base_guideline_ids(raw: dict[str, Any], records: list[SkillRecord]) -> list[str]:
    valid = {str(record.metadata.get("skill_id")) for record in records}
    values = raw.get("request_base_guideline_ids", raw.get("requested_base_guideline_ids", []))
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    requested: list[str] = []
    for value in values:
        skill_id = str(value)
        if skill_id in valid and skill_id not in requested:
            requested.append(skill_id)
        if len(requested) >= 3:
            break
    return requested


def _base_guideline_catalog(records: list[SkillRecord]) -> list[dict[str, Any]]:
    catalog: list[dict[str, Any]] = []
    for record in records:
        metadata = record.metadata if isinstance(record.metadata, dict) else {}
        key = record.key if isinstance(record.key, dict) else {}
        legacy = record.legacy_skill
        catalog.append(
            {
                "skill_id": metadata.get("skill_id"),
                "skill_type": metadata.get("skill_type"),
                "intent": metadata.get("intent") or key.get("intent") or (legacy.intent if legacy else None),
                "matched_evidence": _record_match_evidence(record),
            }
        )
    return catalog


def _match_base_guideline_records(
    records: list[SkillRecord],
    *,
    signatures: list[FailureSignature],
    evidence_packet: dict[str, Any],
    limit: int = 4,
) -> list[SkillRecord]:
    if not records:
        return []
    signature_errors = {str(signature.error_type).lower() for signature in signatures if signature.error_type}
    signature_files = {
        _normalize_match_text(value)
        for signature in signatures
        for value in [*signature.mentioned_files, signature.error_location or ""]
        if value
    }
    evidence_text = _match_context_text(signatures, evidence_packet)
    scored: list[tuple[int, str, SkillRecord, list[str]]] = []
    for record in records:
        metadata = record.metadata if isinstance(record.metadata, dict) else {}
        skill_type = metadata.get("skill_type") or (record.key.get("skill_type") if isinstance(record.key, dict) else None)
        if skill_type != "repair":
            continue
        score = 0
        evidence: list[str] = []
        record_errors = {_normalize_match_text(item) for item in _record_error_types(record)}
        for error in sorted(record_errors):
            if not error:
                continue
            if error in signature_errors or any(error in observed or observed in error for observed in signature_errors):
                score += 4
                evidence.append(f"error_type:{error}")
                break
        record_files = {_normalize_match_text(item) for item in _record_files(record)}
        file_hits = sorted(
            item
            for item in record_files
            if item and _record_file_matches_signature(item, signature_files)
        )
        if file_hits:
            score += 3
            evidence.append(f"file:{file_hits[0]}")
        target_hits = sorted(
            item for item in {_normalize_match_text(value) for value in _record_target_entries(record)}
            if item and item in evidence_text
        )
        if target_hits:
            score += 2
            evidence.append(f"target_entry:{target_hits[0]}")
        log_hits = sorted(
            item for item in {_normalize_match_text(value) for value in _record_log_patterns(record)}
            if item and item in evidence_text
        )
        if log_hits:
            score += 2
            evidence.append("log_pattern")
        if score > 0:
            _set_record_match_evidence(record, evidence)
            scored.append((score, str(metadata.get("skill_id") or ""), record, evidence))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [record for _, _, record, _ in scored[:limit]]


def _record_match_evidence(record: SkillRecord) -> list[str]:
    evidence = getattr(record, "_base_guideline_match_evidence", None)
    if isinstance(evidence, list):
        return [str(item) for item in evidence]
    return []


def _set_record_match_evidence(record: SkillRecord, evidence: list[str]) -> None:
    try:
        object.__setattr__(record, "_base_guideline_match_evidence", list(evidence[:4]))
    except Exception:
        return


def _record_error_types(record: SkillRecord) -> list[str]:
    key = record.key if isinstance(record.key, dict) else {}
    if isinstance(key.get("error_types"), list):
        return key["error_types"]
    retrieval = key.get("retrieval") if isinstance(key.get("retrieval"), dict) else {}
    if isinstance(retrieval.get("error_types"), list):
        return retrieval["error_types"]
    legacy = record.legacy_skill
    if legacy and isinstance(legacy.retrieval_keys.get("error_types"), list):
        return legacy.retrieval_keys["error_types"]
    return []


def _record_files(record: SkillRecord) -> list[str]:
    retrieval = _record_retrieval(record)
    values: list[str] = []
    for key in ("files", "affected_files", "required_files"):
        if isinstance(retrieval.get(key), list):
            values.extend(str(item) for item in retrieval[key])
    legacy = record.legacy_skill
    if legacy and isinstance(legacy.retrieval_keys.get("files"), list):
        values.extend(str(item) for item in legacy.retrieval_keys["files"])
    if legacy and isinstance(legacy.retrieval_keys.get("affected_files"), list):
        values.extend(str(item) for item in legacy.retrieval_keys["affected_files"])
    return values


def _record_target_entries(record: SkillRecord) -> list[str]:
    retrieval = _record_retrieval(record)
    values: list[str] = []
    for key in ("target_entries", "entries", "fields"):
        if isinstance(retrieval.get(key), list):
            values.extend(str(item) for item in retrieval[key])
    legacy = record.legacy_skill
    if legacy and isinstance(legacy.retrieval_keys.get("target_entries"), list):
        values.extend(str(item) for item in legacy.retrieval_keys["target_entries"])
    return values


def _record_log_patterns(record: SkillRecord) -> list[str]:
    retrieval = _record_retrieval(record)
    values = retrieval.get("log_patterns")
    if isinstance(values, list):
        return [str(item) for item in values]
    legacy = record.legacy_skill
    if legacy and isinstance(legacy.retrieval_keys.get("log_patterns"), list):
        return [str(item) for item in legacy.retrieval_keys["log_patterns"]]
    return []


def _record_file_matches_signature(record_file: str, signature_files: set[str]) -> bool:
    if record_file in signature_files:
        return True
    if "*" not in record_file:
        return False
    return any(fnmatch.fnmatchcase(signature_file, record_file) for signature_file in signature_files)


def _record_retrieval(record: SkillRecord) -> dict[str, Any]:
    key = record.key if isinstance(record.key, dict) else {}
    retrieval = key.get("retrieval")
    if isinstance(retrieval, dict):
        return retrieval
    return key


def _match_context_text(signatures: list[FailureSignature], evidence_packet: dict[str, Any]) -> str:
    chunks: list[str] = []
    for signature in signatures:
        chunks.append(signature.model_dump_json())
    for key in ("log_tail", "static_validation", "analysis_results", "reference_field_evidence", "risk_guidance"):
        value = evidence_packet.get(key)
        if value not in (None, "", [], {}):
            chunks.append(json.dumps(value, ensure_ascii=False, default=str))
    relevant_files = evidence_packet.get("relevant_case_files")
    if isinstance(relevant_files, dict):
        chunks.extend(str(path) for path in relevant_files.keys())
    return _normalize_match_text("\n".join(chunks))


def _normalize_match_text(value: Any) -> str:
    return str(value).replace("\\", "/").strip().strip('"').lower()


def _validate_plan(
    raw: dict[str, Any],
    *,
    allowed_tools: set[str],
    skill_id: str | None,
    supporting_skill_ids: list[str] | None = None,
    strategy: str = "skill_guided_llm_repair",
    evidence_packet: dict[str, Any] | None = None,
) -> RepairPlan:
    allowed_tools = set(allowed_tools)
    allowed_tools.add("validate_case_static")
    guard_active = _postprocess_unconverged_tool_guard_active(evidence_packet)
    if guard_active:
        allowed_tools = _postprocess_unconverged_guarded_allowed_tools(
            allowed_tools,
            evidence_packet,
            skill_id=skill_id,
        )
    raw_diagnosis = str(raw.get("diagnosis") or "")
    if guard_active or "continue_to_convergence" in raw_diagnosis.lower():
        allowed_tools.add("prepare_solver_continuation_from_latest_time")
    modifications: list[dict[str, Any]] = []
    warnings = [str(item) for item in raw.get("warnings", [])]
    if guard_active:
        warnings.append(
            "Postprocess convergence is not strict yet; repair planning is limited to inspection, bounded numerical "
            "solver-control repair, and latest-time continuation before boundary-condition, turbulence/model, mesh, "
            "or normalization edits."
        )
    raw_modifications = raw.get("modifications", [])
    if not isinstance(raw_modifications, list):
        raw_modifications = []
    fallback_reference_fields: set[str] = set()
    missing_initial_context = _has_missing_initial_field_evidence(evidence_packet)
    planned_initial_writes = _planned_initial_field_writes(raw_modifications)
    existing_case_files = _evidence_case_files(evidence_packet)
    planned_patch_targets = _planned_field_patch_targets(raw_modifications)
    created_field_targets: set[str] = set()
    placeholder_created_field_targets: set[str] = set()
    copied_field_targets: set[str] = set()
    reference_source_case_path = _reference_source_case_path(evidence_packet)
    reference_preferred_field = _reference_preferred_field_name(evidence_packet)
    reference_repair_fields: set[str] = set()
    reference_lookup_fields: set[str] = set()
    for item in raw_modifications:
        tool_name = item.get("tool_name")
        if tool_name not in allowed_tools:
            warnings.append(f"Skipped disallowed repair MCP tool from LLM plan: {tool_name}")
            continue
        arguments = item.get("arguments", {})
        if not isinstance(arguments, dict):
            warnings.append(f"Skipped repair action with non-object arguments: {tool_name}")
            continue
        arguments = _normalize_tool_arguments(tool_name, arguments)
        if tool_name == "raise_field_relaxation_factors":
            arguments = _ensure_raise_field_relaxation_targets(arguments, warnings)
        if tool_name == "find_reference_field_file" and reference_source_case_path and not arguments.get("source_case_path"):
            arguments["source_case_path"] = reference_source_case_path
        if tool_name == "find_reference_field_file":
            lookup_field = str(arguments.get("field_name") or "").strip()
            if lookup_field:
                reference_lookup_fields.add(lookup_field)
        if tool_name == "create_field_file":
            arguments = _normalize_created_field_for_solver(arguments, evidence_packet, warnings)
            create_target = _created_field_target(arguments)
            if create_target and create_target in existing_case_files:
                warnings.append(
                    f"Skipped create_field_file for existing {create_target}; patch only the required entry instead."
                )
                continue
            if create_target in created_field_targets and (
                create_target in placeholder_created_field_targets
                or not _create_field_has_boundary_entries(arguments)
            ):
                warnings.append(
                    f"Skipped duplicate create_field_file for {create_target}; create once, then patch or reconcile."
                )
                continue
            field_name = str(arguments.get("field_name") or "").strip()
            if (
                reference_source_case_path
                and field_name
                and field_name not in reference_repair_fields
                and (not reference_preferred_field or field_name == reference_preferred_field)
            ):
                reference_repair_fields.add(field_name)
                fallback_create = _generic_missing_field_template_modification(
                    field_name,
                    case_path=str(arguments.get("case_path") or "${case_path}"),
                    evidence_packet=evidence_packet,
                    warnings=warnings,
                    base_arguments=arguments,
                )
                modifications.extend(
                    _reference_field_copy_modifications(
                        field_name,
                        case_path=str(arguments.get("case_path") or "${case_path}"),
                        source_case_path=reference_source_case_path,
                        include_lookup=True,
                        fallback_create=fallback_create,
                        include_reconcile="reconcile_boundary_fields" in allowed_tools,
                    )
                )
                if fallback_create is None:
                    warnings.append(
                        f"Replaced create_field_file fallback for 0/{field_name} with reference lookup/copy "
                        "because a selected reference source case is available."
                    )
                else:
                    warnings.append(
                        f"Replaced create_field_file fallback for 0/{field_name} with reference lookup/copy "
                        "because a selected reference source case is available; retained a generic template fallback "
                        "if the reference field is absent."
                    )
                continue
            if reference_source_case_path and field_name in reference_repair_fields:
                warnings.append(
                    f"Skipped create_field_file fallback for 0/{field_name}; reference copy is already planned."
                )
                continue
            if create_target:
                created_field_targets.add(create_target)
                if not _create_field_has_boundary_entries(arguments):
                    placeholder_created_field_targets.add(create_target)
        if (
            tool_name == "find_reference_field_file"
            and str(arguments.get("field_name") or "").strip() == "p"
            and not arguments.get("source_case_path")
            and "create_field_file" in allowed_tools
        ):
            fallback_reference_fields.add("p")
            pressure_modification = _create_pressure_field_modification(arguments, evidence_packet, warnings)
            if pressure_modification is None:
                warnings.append(
                    "Skipped conservative missing 0/p fallback for compressible solver because no explicit "
                    "initial pressure or reference source was available."
                )
                continue
            pressure_target = _created_field_target(pressure_modification["arguments"])
            if pressure_target and pressure_target in existing_case_files:
                warnings.append(
                    f"Skipped missing-field fallback for existing {pressure_target}; "
                    "patch only the required pressure entries instead."
                )
                continue
            warnings.append(
                "Replaced reference-field lookup for missing 0/p with conservative create_field_file fallback because no reference source was available."
            )
            if pressure_target:
                created_field_targets.add(pressure_target)
                if not _create_field_has_boundary_entries(pressure_modification["arguments"]):
                    placeholder_created_field_targets.add(pressure_target)
            modifications.append(pressure_modification)
            if "reconcile_boundary_fields" in allowed_tools:
                modifications.append(
                    {
                        "operation": "mcp_tool",
                        "tool_name": "reconcile_boundary_fields",
                        "arguments": {
                            "case_path": "${case_path}",
                            "field_paths": ["0/p"],
                            "apply_missing": True,
                        },
                    }
                )
            continue
        if (
            tool_name == "copy_field_file_from_reference"
            and "p" in fallback_reference_fields
            and _copy_uses_reference_placeholder(arguments)
        ):
            warnings.append("Skipped placeholder pressure-field copy after create_field_file fallback.")
            continue
        if tool_name == "copy_field_file_from_reference":
            copy_target = _copied_field_target(arguments)
            copy_field = copy_target.split("/", 1)[1] if copy_target and copy_target.startswith("0/") else None
            if copy_field and copy_field in reference_lookup_fields:
                arguments["reference_file"] = "${found_reference_file}"
                arguments["target_relative_path"] = copy_target
            if copy_target and copy_target in copied_field_targets:
                warnings.append(
                    f"Skipped duplicate copy_field_file_from_reference for {copy_target}; "
                    "the field is already copied by an earlier repair action."
                )
                continue
        expanded = _expand_regex_final_solver_patch(tool_name, arguments)
        if expanded:
            warnings.append("Expanded regex-style Final solver patch into concrete fvSolution solver entries.")
            modifications.extend(expanded)
        else:
            modifications.append({"operation": "mcp_tool", "tool_name": tool_name, "arguments": arguments})
            modifications.extend(
                _latest_time_field_patch_followups(
                    tool_name,
                    arguments,
                    evidence_packet=evidence_packet,
                    skill_id=skill_id,
                    planned_patch_targets=planned_patch_targets,
                    warnings=warnings,
                )
            )
            if (
                missing_initial_context
                and tool_name == "find_reference_field_file"
                and "copy_field_file_from_reference" in allowed_tools
            ):
                field_name = str(arguments.get("field_name") or "").strip()
                if (
                    field_name
                    and field_name not in reference_repair_fields
                    and (field_name not in planned_initial_writes or reference_source_case_path)
                ):
                    modifications.append(
                        {
                            "operation": "mcp_tool",
                            "tool_name": "copy_field_file_from_reference",
                            "arguments": {
                                "case_path": arguments.get("case_path") or "${case_path}",
                                "reference_file": "${found_reference_file}",
                                "target_relative_path": f"0/{field_name}",
                            },
                        }
                    )
                    copied_field_targets.add(f"0/{field_name}")
                    warnings.append(
                        f"Added copy_field_file_from_reference after reference lookup for missing 0/{field_name}; "
                        "reference lookup alone is diagnostic and does not repair the case."
                    )
                    fallback_create = _generic_missing_field_template_modification(
                        field_name,
                        case_path=str(arguments.get("case_path") or "${case_path}"),
                        evidence_packet=evidence_packet,
                        warnings=warnings,
                    )
                    if fallback_create is not None:
                        modifications.append(fallback_create)
                        warnings.append(
                            f"Added generic create_field_file template fallback for missing 0/{field_name} "
                            "in case the selected reference source has no same-field file."
                        )
                    reference_repair_fields.add(field_name)
                    if "reconcile_boundary_fields" in allowed_tools:
                        modifications.append(
                            {
                                "operation": "mcp_tool",
                                "tool_name": "reconcile_boundary_fields",
                                "arguments": {
                                    "case_path": arguments.get("case_path") or "${case_path}",
                                    "field_paths": [f"0/{field_name}"],
                                    "apply_missing": True,
                                },
                            }
                        )
            if tool_name == "copy_field_file_from_reference":
                copy_target = _copied_field_target(arguments)
                if copy_target:
                    copied_field_targets.add(copy_target)
        if tool_name == "create_field_file" and "reconcile_boundary_fields" in allowed_tools:
            modifications.append(
                {
                    "operation": "mcp_tool",
                    "tool_name": "reconcile_boundary_fields",
                    "arguments": {
                        "case_path": "${case_path}",
                        "field_paths": [f"{str(arguments.get('location', '0')).strip('/') or '0'}/{arguments.get('field_name')}"],
                        "apply_missing": True,
                    },
                }
            )
    modifications.extend(
        _intent_initial_field_patch_modifications(
            evidence_packet=evidence_packet,
            allowed_tools=allowed_tools,
            existing_case_files=existing_case_files,
            modifications=modifications,
            warnings=warnings,
        )
    )
    normalization_diagnosis = (
        f"continue_to_convergence; {raw_diagnosis}" if guard_active else raw_diagnosis
    )
    modifications = _normalize_continue_to_convergence_runtime_controls(
        modifications,
        diagnosis=normalization_diagnosis,
        allowed_tools=allowed_tools,
        evidence_packet=evidence_packet,
        warnings=warnings,
    )
    if raw_modifications and (not modifications or modifications[-1].get("tool_name") != "validate_case_static"):
        if "validate_case_static" in allowed_tools:
            modifications.append(
                {
                    "operation": "mcp_tool",
                    "tool_name": "validate_case_static",
                    "arguments": {"case_path": "${case_path}"},
                }
            )
    return RepairPlan(
        diagnosis=str(raw.get("diagnosis", "LLM skill-guided repair plan")),
        skill_usage={
            "agent": "RepairAgent",
            "strategy": strategy,
            "skill_id": skill_id,
            "supporting_skill_ids": supporting_skill_ids or [],
            "warnings": warnings,
            "use_skill": bool(raw.get("use_skill", True)),
            "requested_base_guideline_ids": _raw_requested_base_guideline_ids(raw),
        },
        modifications=modifications,
    )


RUNTIME_CONTROL_KEYS = {
    "startfrom",
    "starttime",
    "stopat",
    "endtime",
    "writetime",
    "writeinterval",
    "deltat",
    "maxco",
    "maxdeltat",
    "adjusttimestep",
}


def _normalize_continue_to_convergence_runtime_controls(
    modifications: list[dict[str, Any]],
    *,
    diagnosis: str,
    allowed_tools: set[str],
    evidence_packet: dict[str, Any] | None,
    warnings: list[str],
) -> list[dict[str, Any]]:
    if "continue_to_convergence" not in diagnosis.lower():
        return modifications
    normalized: list[dict[str, Any]] = []
    continuation_args: dict[str, Any] | None = None
    for modification in modifications:
        tool_name = str(modification.get("tool_name") or "")
        arguments = modification.get("arguments") if isinstance(modification.get("arguments"), dict) else {}
        if tool_name == "prepare_solver_continuation_from_latest_time":
            continuation_args = _valid_continuation_arguments(arguments, evidence_packet)
            normalized.append(
                {
                    **modification,
                    "arguments": continuation_args,
                }
            )
            continue
        if tool_name == "patch_dictionary_entry" and _is_runtime_control_patch(arguments):
            if continuation_args is None:
                continuation_args = _continuation_arguments_from_runtime_patch(arguments, evidence_packet)
            else:
                continuation_args = _merge_runtime_patch_into_continuation_args(continuation_args, arguments)
            warnings.append(
                "Replaced direct runtime-control patch with prepare_solver_continuation_from_latest_time "
                "for continue_to_convergence."
            )
            continue
        normalized.append(modification)
    if continuation_args is None:
        if "prepare_solver_continuation_from_latest_time" not in allowed_tools:
            warnings.append(
                "continue_to_convergence requested, but prepare_solver_continuation_from_latest_time is not allowed "
                "by the current tool context."
            )
            return normalized
        continuation_args = _default_continuation_arguments_from_evidence(evidence_packet)
        warnings.append(
            "Added prepare_solver_continuation_from_latest_time because continue_to_convergence needs the runtime "
            "extension MCP tool."
        )
    if "prepare_solver_continuation_from_latest_time" not in allowed_tools:
        return normalized
    if not any(item.get("tool_name") == "prepare_solver_continuation_from_latest_time" for item in normalized):
        insert_at = len(normalized)
        for index, item in enumerate(normalized):
            if item.get("tool_name") == "validate_case_static":
                insert_at = index
                break
        normalized.insert(
            insert_at,
            {
                "operation": "mcp_tool",
                "tool_name": "prepare_solver_continuation_from_latest_time",
                "arguments": continuation_args,
            },
        )
    return normalized


def _is_runtime_control_patch(arguments: dict[str, Any]) -> bool:
    key = str(arguments.get("key") or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if key not in RUNTIME_CONTROL_KEYS:
        return False
    relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip("/")
    return relative_path in {"system/controlDict", "system/fvSolution", "system/fvSchemes"} or relative_path.startswith(
        "system/"
    )


def _continuation_arguments_from_runtime_patch(
    arguments: dict[str, Any],
    evidence_packet: dict[str, Any] | None,
) -> dict[str, Any]:
    continuation = _default_continuation_arguments_from_evidence(evidence_packet)
    return _merge_runtime_patch_into_continuation_args(continuation, arguments)


def _merge_runtime_patch_into_continuation_args(
    continuation: dict[str, Any],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(continuation)
    key = str(arguments.get("key") or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    value = _as_float(arguments.get("value"))
    if key == "endtime" and value is not None:
        merged.pop("additional_time", None)
        merged["end_time"] = value
    elif key == "writeinterval" and value is not None:
        merged["write_interval"] = value
    return merged


def _valid_continuation_arguments(
    arguments: dict[str, Any],
    evidence_packet: dict[str, Any] | None,
) -> dict[str, Any]:
    normalized = _normalize_tool_arguments("prepare_solver_continuation_from_latest_time", arguments)
    if normalized.get("end_time") is None and normalized.get("additional_time") is None:
        fallback = _default_continuation_arguments_from_evidence(evidence_packet)
        normalized = {**fallback, **normalized}
    return normalized


def _default_continuation_arguments_from_evidence(evidence_packet: dict[str, Any] | None) -> dict[str, Any]:
    latest = _latest_postprocess_history_time(evidence_packet)
    previous = _previous_postprocess_history_time(evidence_packet)
    if latest is not None and previous is not None and latest > previous:
        additional = max(100.0, latest - previous)
    elif latest is not None and latest > 0:
        additional = max(100.0, min(2000.0, latest * 0.25))
    else:
        additional = 1000.0
    return {
        "case_path": "${case_path}",
        "additional_time": additional,
    }


def _latest_postprocess_history_time(evidence_packet: dict[str, Any] | None) -> float | None:
    history = _postprocess_history_from_evidence(evidence_packet)
    for item in reversed(history):
        value = _as_float(item.get("last_time"))
        if value is not None:
            return value
    return None


def _previous_postprocess_history_time(evidence_packet: dict[str, Any] | None) -> float | None:
    history = _postprocess_history_from_evidence(evidence_packet)
    values = [_as_float(item.get("last_time")) for item in history]
    values = [value for value in values if value is not None]
    return values[-2] if len(values) >= 2 else None


def _postprocess_history_from_evidence(evidence_packet: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(evidence_packet, dict):
        return []
    feedback = evidence_packet.get("postprocess_quality_feedback")
    if not isinstance(feedback, dict):
        return []
    history = feedback.get("history")
    if not isinstance(history, list):
        return []
    return [item for item in history if isinstance(item, dict)]


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _has_missing_initial_field_evidence(evidence_packet: dict[str, Any] | None) -> bool:
    if not isinstance(evidence_packet, dict):
        return False
    signatures = evidence_packet.get("failure_signatures")
    if isinstance(signatures, list):
        for signature in signatures:
            if not isinstance(signature, dict):
                continue
            if signature.get("error_type") == "missing_initial_field_from_solver_entry":
                return True
            if signature.get("error_type") in {"missing_file", "missing_field_file"}:
                files = signature.get("mentioned_files") or []
                if any(str(item).replace("\\", "/").split("/0/", 1)[-1].startswith("0/") or "/0/" in str(item).replace("\\", "/") for item in files):
                    return True
    static_validation = evidence_packet.get("static_validation")
    findings = []
    if isinstance(static_validation, dict):
        artifacts = static_validation.get("artifacts")
        if isinstance(artifacts, dict) and isinstance(artifacts.get("findings"), list):
            findings.extend(artifacts["findings"])
        diagnostics = static_validation.get("diagnostics")
        if isinstance(diagnostics, list):
            findings.extend(diagnostics)
    return any(isinstance(item, dict) and item.get("type") == "missing_initial_field_from_solver_entry" for item in findings)


def _evidence_case_files(evidence_packet: dict[str, Any] | None) -> set[str]:
    if not isinstance(evidence_packet, dict):
        return set()
    relevant = evidence_packet.get("relevant_case_files")
    if isinstance(relevant, dict):
        values = relevant.keys()
    elif isinstance(relevant, list):
        values = relevant
    else:
        return set()
    return {str(item).replace("\\", "/").strip("/") for item in values if item}


def _planned_initial_field_writes(raw_modifications: list[Any]) -> set[str]:
    fields: set[str] = set()
    for item in raw_modifications:
        if not isinstance(item, dict):
            continue
        tool_name = item.get("tool_name")
        arguments = item.get("arguments")
        if not isinstance(arguments, dict):
            continue
        normalized = _normalize_tool_arguments(str(tool_name), arguments)
        if tool_name == "create_field_file":
            field_name = str(normalized.get("field_name") or "").strip()
            if field_name:
                fields.add(field_name)
        elif tool_name == "copy_field_file_from_reference":
            target = str(normalized.get("target_relative_path") or "").replace("\\", "/").strip()
            if target.startswith("0/") and len(target.split("/")) == 2:
                fields.add(target.split("/", 1)[1])
    return fields


def _planned_field_patch_targets(raw_modifications: list[Any]) -> set[tuple[str, str]]:
    targets: set[tuple[str, str]] = set()
    for item in raw_modifications:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_name") or "")
        arguments = item.get("arguments")
        if not isinstance(arguments, dict):
            continue
        normalized = _normalize_tool_arguments(tool_name, arguments)
        if tool_name == "patch_dictionary_entry":
            rel = str(normalized.get("relative_path") or "").replace("\\", "/").strip("/")
            key = str(normalized.get("key") or "").strip()
            if rel and key:
                targets.add((rel, key))
        elif tool_name == "patch_boundary_field":
            rel = str(normalized.get("field_relative_path") or "").replace("\\", "/").strip("/")
            patch_name = str(normalized.get("patch_name") or "").strip()
            if rel and patch_name:
                targets.add((rel, f"boundaryField/{patch_name}"))
    return targets


def _latest_time_field_patch_followups(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    evidence_packet: dict[str, Any] | None,
    skill_id: str | None,
    planned_patch_targets: set[tuple[str, str]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    if skill_id != POSTPROCESS_EXPLICIT_PARAMETER_CONSISTENCY_SKILL_ID:
        return []
    if tool_name not in {"patch_dictionary_entry", "patch_boundary_field"}:
        return []
    case_path_text = str((evidence_packet or {}).get("case_path") or "").strip()
    if not case_path_text:
        return []
    case_path = Path(case_path_text)
    latest = _latest_numeric_time_directory_name(case_path)
    if latest is None or latest == "0":
        return []

    if tool_name == "patch_dictionary_entry":
        rel_key = "relative_path"
        entry_key = str(arguments.get("key") or "").strip()
        target_marker = entry_key
    else:
        rel_key = "field_relative_path"
        patch_name = str(arguments.get("patch_name") or "").strip()
        if not patch_name:
            return []
        target_marker = f"boundaryField/{patch_name}"

    rel = str(arguments.get(rel_key) or "").replace("\\", "/").strip("/")
    latest_rel = _latest_time_counterpart(case_path, rel, latest)
    if latest_rel is None:
        return []
    if (latest_rel, target_marker) in planned_patch_targets:
        return []
    followup_arguments = dict(arguments)
    followup_arguments[rel_key] = latest_rel
    warnings.append(
        f"Added latest-time counterpart patch for {rel} -> {latest_rel} because solver continuation starts from latestTime."
    )
    return [{"operation": "mcp_tool", "tool_name": tool_name, "arguments": followup_arguments}]


def _latest_time_counterpart(case_path: Path, relative_path: str, latest: str) -> str | None:
    parts = relative_path.replace("\\", "/").strip("/").split("/")
    if len(parts) != 2 or parts[0] != "0" or not parts[1]:
        return None
    candidate = f"{latest}/{parts[1]}"
    if not (case_path / candidate).is_file():
        return None
    return candidate


def _latest_numeric_time_directory_name(case_path: Path) -> str | None:
    best_value: float | None = None
    best_name: str | None = None
    if not case_path.is_dir():
        return None
    for item in case_path.iterdir():
        if not item.is_dir():
            continue
        name = item.name
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", name):
            continue
        try:
            value = float(name)
        except ValueError:
            continue
        if best_value is None or value > best_value:
            best_value = value
            best_name = name
    return best_name


def _intent_initial_field_patch_modifications(
    *,
    evidence_packet: dict[str, Any] | None,
    allowed_tools: set[str],
    existing_case_files: set[str],
    modifications: list[dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    if "patch_dictionary_entry" not in allowed_tools:
        return []
    relevant_files = (evidence_packet or {}).get("relevant_case_files") if isinstance(evidence_packet, dict) else None
    if not isinstance(relevant_files, dict):
        return []
    solver = str((evidence_packet or {}).get("solver") or "").strip()
    additions: list[dict[str, Any]] = []
    for field_name, initial_value in _intent_initial_fields(evidence_packet).items():
        rel = f"0/{field_name}"
        if rel not in existing_case_files:
            continue
        text = relevant_files.get(rel) or relevant_files.get(rel.replace("/", "\\"))
        if not isinstance(text, str):
            continue
        if primitive_entry(text, "internalField") != initial_value and not _entry_patch_planned(
            modifications, rel, "internalField"
        ):
            additions.append(
                {
                    "operation": "mcp_tool",
                    "tool_name": "patch_dictionary_entry",
                    "arguments": {
                        "case_path": "${case_path}",
                        "relative_path": rel,
                        "key": "internalField",
                        "value": initial_value,
                    },
                }
            )
            warnings.append(
                f"Aligned existing {rel} internalField with explicit parsed user-intent initial-field evidence."
            )
        dimensions = _field_contract_dimensions_from_evidence(field_name, solver)
        if dimensions and primitive_entry(text, "dimensions") != dimensions and not _entry_patch_planned(
            modifications, rel, "dimensions"
        ):
            additions.append(
                {
                    "operation": "mcp_tool",
                    "tool_name": "patch_dictionary_entry",
                    "arguments": {
                        "case_path": "${case_path}",
                        "relative_path": rel,
                        "key": "dimensions",
                        "value": dimensions,
                    },
                }
            )
            warnings.append(f"Aligned existing {rel} dimensions with solver/field contract.")
    return additions


def _intent_initial_fields(evidence_packet: dict[str, Any] | None) -> dict[str, str]:
    fields: dict[str, str] = {}
    if not isinstance(evidence_packet, dict):
        return fields
    evidence = evidence_packet.get("case_intent_evidence")
    if not isinstance(evidence, dict):
        return fields
    parameters = evidence.get("explicit_parameters")
    if not isinstance(parameters, list):
        return fields
    for item in parameters:
        if not isinstance(item, dict) or str(item.get("kind") or "").lower() != "initial_field":
            continue
        field = _normalize_field_name(str(item.get("name") or ""))
        value = str(item.get("value") or "").strip()
        if field and (value.startswith("uniform ") or value.startswith("nonuniform ")):
            fields[field] = value
    return fields


def _entry_patch_planned(modifications: list[dict[str, Any]], relative_path: str, key: str) -> bool:
    normalized_path = relative_path.replace("\\", "/").strip("/")
    for item in modifications:
        if item.get("tool_name") != "patch_dictionary_entry":
            continue
        arguments = item.get("arguments")
        if not isinstance(arguments, dict):
            continue
        if str(arguments.get("relative_path") or "").replace("\\", "/").strip("/") != normalized_path:
            continue
        if str(arguments.get("key") or "") == key:
            return True
    return False


def _copied_field_target(arguments: dict[str, Any]) -> str | None:
    target = str(arguments.get("target_relative_path") or "").replace("\\", "/").strip(" /")
    if target:
        return target
    reference_file = str(arguments.get("reference_file") or "").replace("\\", "/").rstrip("/")
    if not reference_file or reference_file.startswith("${"):
        return None
    field_name = reference_file.rsplit("/", 1)[-1].strip()
    return f"0/{field_name}" if field_name else None


def _reference_source_case_path(evidence_packet: dict[str, Any] | None) -> str | None:
    if not isinstance(evidence_packet, dict):
        return None
    evidence = evidence_packet.get("reference_field_evidence")
    if isinstance(evidence, dict) and evidence.get("source_case_path"):
        return str(evidence["source_case_path"])
    return None


def _reference_preferred_field_name(evidence_packet: dict[str, Any] | None) -> str | None:
    if not isinstance(evidence_packet, dict):
        return None
    evidence = evidence_packet.get("reference_field_evidence")
    if isinstance(evidence, dict) and evidence.get("field_name"):
        return str(evidence["field_name"]).strip() or None
    return None


def _reference_field_copy_modifications(
    field_name: str,
    *,
    case_path: str,
    source_case_path: str,
    include_lookup: bool,
    fallback_create: dict[str, Any] | None = None,
    include_reconcile: bool,
) -> list[dict[str, Any]]:
    modifications: list[dict[str, Any]] = []
    if include_lookup:
        modifications.append(
            {
                "operation": "mcp_tool",
                "tool_name": "find_reference_field_file",
                "arguments": {
                    "case_path": case_path,
                    "field_name": field_name,
                    "source_case_path": source_case_path,
                },
            }
        )
    modifications.append(
        {
            "operation": "mcp_tool",
            "tool_name": "copy_field_file_from_reference",
            "arguments": {
                "case_path": case_path,
                "reference_file": "${found_reference_file}",
                "target_relative_path": f"0/{field_name}",
            },
        }
    )
    if fallback_create is not None:
        modifications.append(fallback_create)
    if include_reconcile:
        modifications.append(
            {
                "operation": "mcp_tool",
                "tool_name": "reconcile_boundary_fields",
                "arguments": {
                    "case_path": case_path,
                    "field_paths": [f"0/{field_name}"],
                    "apply_missing": True,
                },
            }
        )
    return modifications


def _generic_missing_field_template_modification(
    field_name: str,
    *,
    case_path: str,
    evidence_packet: dict[str, Any] | None,
    warnings: list[str],
    base_arguments: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    field = _normalize_field_name(field_name)
    solver = str((evidence_packet or {}).get("solver") or "").strip()
    if field == "p":
        return _create_pressure_field_modification({"case_path": case_path}, evidence_packet, warnings)
    explicit = _intent_initial_field_value(evidence_packet, field)
    if not explicit and field not in {"k", "epsilon", "omega", "nuTilda", "nut"}:
        return None
    dimensions = _field_contract_dimensions_from_evidence(field, solver)
    if not dimensions:
        return None
    base = dict(base_arguments or {})
    internal_field = explicit or _generic_initial_field_value(field, evidence_packet)
    if not internal_field:
        return None
    foam_class = str(base.get("foam_class") or _generic_field_class(field)).strip()
    boundary_field = base.get("boundary_field")
    if not _create_field_has_boundary_entries({"boundary_field": boundary_field}) or _boundary_field_is_auto_placeholder(
        boundary_field
    ):
        boundary_field = {}
    return {
        "operation": "mcp_tool",
        "tool_name": "create_field_file",
        "arguments": {
            "case_path": case_path,
            "field_name": field,
            "foam_class": foam_class,
            "dimensions": dimensions,
            "internal_field": internal_field,
            "boundary_field": boundary_field,
        },
    }


def _generic_field_class(field_name: str) -> str:
    if field_name == "U":
        return "volVectorField"
    return "volScalarField"


def _boundary_field_is_auto_placeholder(boundary_field: Any) -> bool:
    if isinstance(boundary_field, str):
        return boundary_field.strip().lower() in {"auto", "infer", "from_mesh", "auto_from_mesh"}
    if isinstance(boundary_field, dict) and len(boundary_field) == 1:
        value = next(iter(boundary_field.values()))
        return isinstance(value, str) and value.strip().lower() in {"auto", "infer", "from_mesh", "auto_from_mesh"}
    return False


def _generic_initial_field_value(field_name: str, evidence_packet: dict[str, Any] | None) -> str | None:
    if field_name == "nuTilda":
        nu = _kinematic_viscosity_from_evidence(evidence_packet)
        if nu is not None and nu > 0:
            return f"uniform {_format_openfoam_scalar(3.0 * nu)}"
        return "uniform 1e-06"
    if field_name == "nut":
        return "uniform 0"
    if field_name in {"k", "epsilon", "omega"}:
        return "uniform 1e-06"
    return None


def _kinematic_viscosity_from_evidence(evidence_packet: dict[str, Any] | None) -> float | None:
    if not isinstance(evidence_packet, dict):
        return None
    case_intent = evidence_packet.get("case_intent_evidence")
    if isinstance(case_intent, dict):
        for item in case_intent.get("derived_parameters") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("symbol") or item.get("name") or "").lower() in {"nu", "kinematic_viscosity"}:
                value = _as_float(item.get("value"))
                if value is not None:
                    return value
        for item in case_intent.get("explicit_parameters") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("name") or "").strip().lower() in {"nu", "kinematic_viscosity"}:
                value = _as_float(item.get("value"))
                if value is not None:
                    return value
    relevant_files = evidence_packet.get("relevant_case_files")
    text = None
    if isinstance(relevant_files, dict):
        text = relevant_files.get("constant/transportProperties") or relevant_files.get(
            "constant\\transportProperties"
        )
    if isinstance(text, str):
        match = re.search(
            r"(?m)^\s*nu\s+(?:\[[^\]]+\]\s*)?([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*;",
            text,
        )
        if match:
            return _as_float(match.group(1))
    return None


def _as_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _format_openfoam_scalar(value: float) -> str:
    return f"{value:.12g}"


def _create_pressure_field_modification(
    arguments: dict[str, Any],
    evidence_packet: dict[str, Any] | None,
    warnings: list[str],
) -> dict[str, Any] | None:
    solver = str((evidence_packet or {}).get("solver") or "").strip()
    intent_pressure = _intent_initial_field_value(evidence_packet, "p")
    if _solver_uses_dynamic_pressure(solver) and not intent_pressure:
        return None
    dimensions = _field_contract_dimensions_from_evidence("p", solver) or "[0 2 -2 0 0 0 0]"
    internal_field = intent_pressure or "uniform 0"
    if intent_pressure:
        warnings.append("Used explicit parsed user-intent initial pressure for missing 0/p fallback.")
    return {
        "operation": "mcp_tool",
        "tool_name": "create_field_file",
        "arguments": {
            "case_path": arguments.get("case_path") or "${case_path}",
            "field_name": "p",
            "foam_class": "volScalarField",
            "dimensions": dimensions,
            "internal_field": internal_field,
            "boundary_field": {},
        },
    }


def _created_field_target(arguments: dict[str, Any]) -> str:
    location = str(arguments.get("location") or "0").replace("\\", "/").strip("/") or "0"
    field_name = str(arguments.get("field_name") or "").strip()
    return f"{location}/{field_name}" if field_name else location


def _create_field_has_boundary_entries(arguments: dict[str, Any]) -> bool:
    boundary_field = arguments.get("boundary_field")
    return isinstance(boundary_field, dict) and any(
        str(patch).strip() and str(body).strip()
        for patch, body in boundary_field.items()
    )


def _normalize_created_field_for_solver(
    arguments: dict[str, Any],
    evidence_packet: dict[str, Any] | None,
    warnings: list[str],
) -> dict[str, Any]:
    field_name = str(arguments.get("field_name") or "").strip()
    solver = str((evidence_packet or {}).get("solver") or "").strip()
    normalized = dict(arguments)
    intent_initial_field = _intent_initial_field_value(evidence_packet, field_name)
    if intent_initial_field and normalized.get("internal_field") != intent_initial_field:
        normalized["internal_field"] = intent_initial_field
        warnings.append(
            f"Set created 0/{field_name} internalField from explicit parsed user-intent initial-field evidence."
        )
    contract_dimensions = _field_contract_dimensions_from_evidence(field_name, solver)
    if contract_dimensions and str(normalized.get("dimensions") or "").strip() != contract_dimensions:
        normalized["dimensions"] = contract_dimensions
        warnings.append(
            f"Corrected created 0/{field_name} dimensions to {contract_dimensions} from solver/field contract."
        )
    if field_name != "p" or solver not in {"pimpleFoam", "simpleFoam", "pisoFoam", "icoFoam"}:
        return normalized
    dimensions = str(arguments.get("dimensions") or "").strip()
    if dimensions == "[0 2 -2 0 0 0 0]":
        return normalized
    normalized["dimensions"] = "[0 2 -2 0 0 0 0]"
    warnings.append(
        "Corrected created pressure field dimensions to kinematic pressure [0 2 -2 0 0 0 0] for incompressible solver."
    )
    return normalized


def _intent_initial_field_value(evidence_packet: dict[str, Any] | None, field_name: str) -> str | None:
    if not isinstance(evidence_packet, dict):
        return None
    evidence = evidence_packet.get("case_intent_evidence")
    if not isinstance(evidence, dict):
        return None
    parameters = evidence.get("explicit_parameters")
    if not isinstance(parameters, list):
        return None
    target = _normalize_field_name(field_name)
    for item in parameters:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").lower() != "initial_field":
            continue
        if _normalize_field_name(str(item.get("name") or "")) != target:
            continue
        value = str(item.get("value") or "").strip()
        if value.startswith("uniform ") or value.startswith("nonuniform "):
            return value
    return None


def _field_contract_dimensions_from_evidence(field_name: str, solver: str | None) -> str | None:
    field = _normalize_field_name(field_name)
    solver_name = str(solver or "").strip()
    if field in {"p", "p_rgh"}:
        if _solver_uses_dynamic_pressure(solver_name):
            return "[1 -1 -2 0 0 0 0]"
        if solver_name in KINEMATIC_PRESSURE_SOLVERS:
            return "[0 2 -2 0 0 0 0]"
        return None
    return DIMENSION_CONTRACTS.get(field)


def _solver_uses_dynamic_pressure(solver: str | None) -> bool:
    solver_name = str(solver or "").strip()
    return bool(solver_name and (solver_name.startswith("rho") or solver_name in DYNAMIC_PRESSURE_SOLVERS))


def _normalize_field_name(field_name: str) -> str:
    name = str(field_name or "").strip()
    lowered = name.lower()
    if lowered == "nutilda":
        return "nuTilda"
    return {
        "velocity": "U",
        "pressure": "p",
        "temperature": "T",
    }.get(lowered, name)


def _copy_uses_reference_placeholder(arguments: dict[str, Any]) -> bool:
    value = str(arguments.get("reference_file") or "").strip().lower()
    return value in {
        "${reference_file}",
        "${found_reference_file}",
        "${reference_candidate}",
        "${reference_file_from_previous}",
        "placeholder_from_find_reference",
    }


def _raw_requested_base_guideline_ids(raw: dict[str, Any]) -> list[str]:
    values: Any = raw.get("request_base_guideline_ids")
    if values in (None, "", []):
        values = raw.get("requested_base_guideline_ids")
    if values in (None, "", []) and isinstance(raw.get("skill_usage"), dict):
        values = raw["skill_usage"].get("requested_base_guideline_ids")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    requested: list[str] = []
    for value in values:
        skill_id = str(value)
        if skill_id and skill_id not in requested:
            requested.append(skill_id)
    return requested


def _expand_regex_final_solver_patch(tool_name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    if tool_name != "patch_dictionary_block":
        return []
    relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip()
    block_name = str(arguments.get("block_name") or "").replace("\\", "/").strip()
    if relative_path == "system/fvSolution" and block_name == "solvers":
        normalized_solvers = _expand_quoted_regex_final_aliases_in_solvers_block(arguments.get("block_body"))
        if normalized_solvers is not None:
            return [
                {
                    "operation": "mcp_tool",
                    "tool_name": "patch_dictionary_block",
                    "arguments": {**arguments, "block_body": normalized_solvers},
                }
            ]
    if relative_path != "system/fvSolution" or not block_name.startswith("solvers/"):
        return []
    leaf = block_name.rsplit("/", 1)[-1]
    match = re.fullmatch(r"\(([^()]+)\)Final", leaf)
    if not match:
        return []
    fields = [item.strip() for item in match.group(1).split("|") if item.strip()]
    if len(fields) < 2:
        return []
    block_body = arguments.get("block_body")
    return [
        {
            "operation": "mcp_tool",
            "tool_name": "patch_dictionary_block",
            "arguments": {
                **arguments,
                "block_name": f"solvers/{field}Final",
                "block_body": block_body,
            },
        }
        for field in fields
    ]


def _expand_quoted_regex_final_aliases_in_solvers_block(block_body: Any) -> str | None:
    text = str(block_body or "")
    blocks = named_blocks(text)
    if not blocks:
        return None
    block_by_name = {block.name: block for block in blocks}
    changed = False
    rendered: list[str] = []
    for block in blocks:
        match = re.fullmatch(r"\(([^()]+)\)Final", block.name)
        alias = re.fullmatch(r'\s*\$"([^"]+)"\s*;\s*', block.body.strip())
        if match and alias:
            source_name = alias.group(1)
            source = block_by_name.get(source_name)
            if source is None:
                rendered.append(_format_dictionary_block(block.name, block.body))
                continue
            fields = [item.strip() for item in match.group(1).split("|") if item.strip()]
            if len(fields) < 2:
                rendered.append(_format_dictionary_block(block.name, block.body))
                continue
            final_body = _final_solver_body_from_source(source.body)
            for field in fields:
                rendered.append(_format_dictionary_block(f"{field}Final", final_body))
            changed = True
            continue
        rendered.append(_format_dictionary_block(block.name, block.body))
    if not changed:
        return None
    return "\n\n".join(rendered)


def _format_dictionary_block(name: str, body: str) -> str:
    safe_name = name if re.fullmatch(r"[A-Za-z_][\w.\-]*", name) else f'"{name}"'
    inner = str(body).strip()
    if inner:
        indented = "\n".join(f"    {line}" if line.strip() else "" for line in inner.splitlines())
        return f"{safe_name}\n{{\n{indented}\n}}"
    return f"{safe_name}\n{{\n}}"


def _final_solver_body_from_source(body: str) -> str:
    text = str(body).strip()
    if re.search(r"(?m)^\s*relTol\s+", text):
        return re.sub(r"(?m)^(\s*relTol\s+)[^;]+;", r"\g<1>0;", text)
    return f"{text}\nrelTol          0;"


def build_runtime_repair_evidence_packet(
    *,
    case_path: Path,
    signatures: list[FailureSignature],
    allowed_tools: set[str],
    execution_artifacts: dict[str, Any] | None = None,
    analysis_results: list[MCPResult] | None = None,
    static_validation: MCPResult | None = None,
    skill_record: SkillRecord | None = None,
    companion_skill_records: list[SkillRecord] | None = None,
    companion_skill_context_roles: dict[str, str] | None = None,
    base_guideline_records: list[SkillRecord] | None = None,
) -> dict[str, Any]:
    """Build the bounded observable context given to the repair LLM.

    The packet is intentionally evidence-first. It lets no-skill repair create new
    experience while keeping broad runtime failures from becoming hard-coded edits.
    """

    execution_artifacts = execution_artifacts or {}
    relevant_case_files = _relevant_file_snapshots_for_generic_repair(case_path, signatures)
    log_tail = str(execution_artifacts.get("tail") or "")
    if not log_tail:
        log_tail = _latest_analysis_tail(analysis_results or [])
    reference_field_evidence = _reference_field_evidence(execution_artifacts, signatures)
    dimension_reference_evidence = _reference_dimension_mismatch_evidence(
        case_path,
        reference_field_evidence,
        signatures,
    )
    if dimension_reference_evidence:
        reference_field_evidence = {
            **(reference_field_evidence or {}),
            **dimension_reference_evidence,
        }
    packet = {
        "case_path_placeholder": "${case_path}",
        "case_path": str(case_path),
        "solver": execution_artifacts.get("solver") or _first_solver(signatures),
        "execution": {
            key: execution_artifacts.get(key)
            for key in (
                "status",
                "simulation_status",
                "return_code",
                "returncode",
                "runtime_seconds",
                "timeout_seconds",
                "timeout_classification",
                "current_time",
                "end_time",
                "progress_fraction",
            )
            if key in execution_artifacts
        },
        "log_files": [str(item) for item in execution_artifacts.get("log_files", []) or []],
        "log_tail": log_tail[-4000:] if log_tail else None,
        "failure_signatures": [signature.model_dump(mode="json") for signature in signatures],
        "static_validation": _mcp_result_summary(static_validation) if static_validation else None,
        "analysis_results": [_mcp_result_summary(result) for result in analysis_results or []],
        "relevant_case_files": relevant_case_files,
        "available_mcp_tools": _tool_catalog(allowed_tools),
        "reference_field_evidence": reference_field_evidence,
        "risk_guidance": _runtime_risk_guidance(signatures, execution_artifacts, log_tail),
        "solver_family_guidance": _solver_family_guidance(
            execution_artifacts.get("solver") or _first_solver(signatures),
            signatures,
            relevant_case_files,
        ),
    }
    case_intent_evidence = _external_case_intent_evidence(execution_artifacts)
    if case_intent_evidence:
        packet["case_intent_evidence"] = case_intent_evidence
    if _program_coupling_evidence_enabled():
        coupling = _program_coupling_summary(case_path)
        if coupling:
            packet["program_coupling_evidence"] = coupling
    external_numerical = _external_numerical_stability_evidence(execution_artifacts)
    if external_numerical:
        packet["external_numerical_stability_evidence"] = external_numerical
    solver_convergence = _external_solver_convergence_evidence(execution_artifacts)
    if solver_convergence:
        packet["solver_convergence_feedback"] = solver_convergence
    postprocess_quality = _external_postprocess_quality_evidence(execution_artifacts)
    if postprocess_quality:
        packet["postprocess_quality_feedback"] = postprocess_quality
    repair_memory = _external_repair_memory_evidence(execution_artifacts)
    if repair_memory:
        packet["repair_memory"] = repair_memory
    repair_feedback = _external_repair_resubmission_feedback(execution_artifacts)
    if repair_feedback:
        packet["repair_resubmission_feedback"] = repair_feedback
    control_functions = _control_dict_function_evidence(case_path, signatures)
    if control_functions:
        packet["control_dict_function_evidence"] = control_functions
    boundary_health = _boundary_condition_health_evidence(case_path, signatures)
    if boundary_health:
        packet["boundary_condition_health"] = boundary_health
    phase_mean_velocity = _phase_mean_velocity_evidence(static_validation, signatures)
    if phase_mean_velocity:
        packet["phase_mean_velocity_evidence"] = phase_mean_velocity
    if skill_record is not None:
        packet["skill_constraints"] = {
            "skill_id": skill_record.metadata.get("skill_id"),
            "skill_type": skill_record.metadata.get("skill_type"),
            "allowed_tools": sorted(_allowed_tools(skill_record)),
            "policy": skill_record.policy,
            "validation": skill_record.validation,
        }
    companion_skill_records = companion_skill_records or []
    companion_skill_context_roles = companion_skill_context_roles or {}
    if companion_skill_records:
        packet["companion_skill_constraints"] = [
            {
                "skill_id": record.metadata.get("skill_id"),
                "context_role": companion_skill_context_roles.get(
                    str(record.metadata.get("skill_id")),
                    "accepted_companion",
                ),
                "skill_type": record.metadata.get("skill_type"),
                "allowed_tools": sorted(_allowed_tools(record)),
                "policy": record.policy,
                "validation": record.validation,
            }
            for record in companion_skill_records
        ]
    base_guideline_records = base_guideline_records or []
    if base_guideline_records:
        packet["base_guideline_constraints"] = [
            {
                "skill_id": record.metadata.get("skill_id"),
                "skill_type": record.metadata.get("skill_type"),
            }
            for record in base_guideline_records
        ]
    return packet


def _external_case_intent_evidence(execution_artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    intent = external.get("case_intent")
    if not isinstance(intent, dict):
        return None
    edit_profile = intent.get("edit_profile")
    explicit_parameters = edit_profile.get("explicit_parameters") if isinstance(edit_profile, dict) else []
    if not isinstance(explicit_parameters, list):
        explicit_parameters = []
    explicit_parameters = [
        item for item in explicit_parameters if isinstance(item, dict)
    ]
    explicit_parameters.extend(_external_postprocess_reference_explicit_parameters(external))
    evidence = {
        "description": str(intent.get("description") or "")[:6000],
        "solver_hint": intent.get("solver_hint"),
        "physics_tags": [str(item) for item in (intent.get("physics_tags") or [])][:20],
        "boundary_requirements": [
            item for item in (intent.get("boundary_requirements") or []) if isinstance(item, dict)
        ][:20],
        "explicit_parameters": explicit_parameters[:40],
        "source": "parsed_user_intent",
    }
    return {key: value for key, value in evidence.items() if value not in (None, "", [], {})}


def _external_postprocess_reference_explicit_parameters(external: dict[str, Any]) -> list[dict[str, Any]]:
    reference_spec = external.get("postprocess_reference_spec")
    if not isinstance(reference_spec, dict):
        return []
    parameters: list[dict[str, Any]] = []
    series_items = reference_spec.get("series")
    if not isinstance(series_items, list):
        return []
    for series in series_items:
        if not isinstance(series, dict):
            continue
        actual = series.get("actual") if isinstance(series.get("actual"), dict) else {}
        for name in ("magUInf", "rhoInf", "pInf"):
            if name not in actual:
                continue
            parameters.append(
                {
                    "kind": "postprocess_normalization",
                    "name": name,
                    "value": actual.get(name),
                    "quantity": series.get("quantity"),
                    "series_id": series.get("series_id"),
                    "actual_kind": actual.get("kind"),
                    "interpretation": (
                        "Explicit reference-normalization value for the requested postprocess quantity; "
                        "use for inlet/internal freestream setup only when consistent with the user intent."
                    ),
                }
            )
    return parameters


def _external_numerical_stability_evidence(execution_artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    diagnostic = external.get("numerical_stability_diagnostic")
    if not isinstance(diagnostic, dict):
        return None
    actions = diagnostic.get("recommended_mcp_actions")
    if not isinstance(actions, list):
        actions = []
    allowed_actions = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        tool_name = str(action.get("tool_name") or "")
        if tool_name not in {
            "set_simple_numerical_stabilization",
            "initialize_positive_thermo_internal_energy",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_pressure_solver_fallback",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_limit_velocity_startup_guard",
            "set_transport_solver_fallback",
        }:
            continue
        allowed_actions.append(
            {
                "tool_name": tool_name,
                "arguments": action.get("arguments") if isinstance(action.get("arguments"), dict) else {},
                "evidence": action.get("evidence") if isinstance(action.get("evidence"), dict) else {},
            }
        )
    evidence = {
        "status": diagnostic.get("status"),
        "summary": diagnostic.get("summary"),
        "mesh_quality": diagnostic.get("mesh_quality") if isinstance(diagnostic.get("mesh_quality"), dict) else {},
        "recommended_mcp_actions": allowed_actions,
    }
    if not any(value not in (None, [], {}) for value in evidence.values()):
        return None
    return evidence


def _external_solver_convergence_evidence(execution_artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    feedback: dict[str, Any] | None = None
    if isinstance(external, dict) and isinstance(external.get("solver_convergence_feedback"), dict):
        feedback = external["solver_convergence_feedback"]
    assessment = feedback.get("convergence_assessment") if isinstance(feedback, dict) else None
    if not isinstance(assessment, dict) and isinstance(external, dict):
        assessment = external.get("solver_convergence_assessment")
    if not isinstance(assessment, dict):
        assessment = execution_artifacts.get("solver_convergence_assessment")
    if not isinstance(assessment, dict):
        return None
    if str(assessment.get("status") or "").strip().lower() == "converged" or assessment.get("converged") is True:
        return None
    source = (
        "external_repair_evidence.solver_convergence_feedback"
        if isinstance(feedback, dict)
        else "execution_artifacts.solver_convergence_assessment"
    )
    evidence = {
        "source": source,
        "summary": feedback.get("summary") if isinstance(feedback, dict) and isinstance(feedback.get("summary"), dict) else {},
        "message": feedback.get("message") if isinstance(feedback, dict) else None,
        "quality_mode": feedback.get("quality_mode") if isinstance(feedback, dict) else None,
        "convergence_assessment": _compact_postprocess_convergence_assessment(assessment),
        "history": [
            _compact_postprocess_history_item(item)
            for item in ((feedback or {}).get("history") or [])
            if isinstance(item, dict)
        ][-6:] if isinstance(feedback, dict) else [],
    }
    return {key: value for key, value in evidence.items() if value not in (None, "", [], {})}


def _external_postprocess_quality_evidence(execution_artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    feedback: dict[str, Any] | None = None
    if isinstance(external, dict) and isinstance(external.get("postprocess_quality_feedback"), dict):
        feedback = external["postprocess_quality_feedback"]
    elif isinstance(execution_artifacts.get("postprocess_comparison"), dict):
        feedback = execution_artifacts["postprocess_comparison"]
    if not isinstance(feedback, dict):
        return None

    physical_feedback = [
        _compact_postprocess_feedback_item(item)
        for item in (feedback.get("physical_feedback") or [])
        if isinstance(item, dict)
    ][:8]
    series_comparisons = [
        _compact_postprocess_series_item(item)
        for item in (feedback.get("series_comparisons") or [])
        if isinstance(item, dict)
    ][:8]
    comparisons = [
        item for item in (feedback.get("comparisons") or []) if isinstance(item, dict)
    ][:8]
    evidence = {
        "source": "external_repair_evidence.postprocess_quality_feedback"
        if isinstance(external, dict) and isinstance(external.get("postprocess_quality_feedback"), dict)
        else "execution_artifacts.postprocess_comparison",
        "summary": feedback.get("summary") if isinstance(feedback.get("summary"), dict) else {},
        "message": feedback.get("message"),
        "convergence_assessment": _compact_postprocess_convergence_assessment(feedback.get("convergence_assessment")),
        "history": [
            _compact_postprocess_history_item(item)
            for item in (feedback.get("history") or [])
            if isinstance(item, dict)
        ][-6:],
        "physical_feedback": physical_feedback,
        "series_comparisons": series_comparisons,
        "comparisons": comparisons,
        "reference_spec": feedback.get("reference_spec") if isinstance(feedback.get("reference_spec"), dict) else {},
    }
    return {key: value for key, value in evidence.items() if value not in (None, "", [], {})}


def _compact_postprocess_convergence_assessment(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    field_status = value.get("field_status") if isinstance(value.get("field_status"), dict) else {}
    compact_fields = {}
    for field, status in list(field_status.items())[:12]:
        if not isinstance(status, dict):
            continue
        compact_fields[str(field)] = {
            key: status.get(key)
            for key in (
                "latest_initial_residual",
                "latest_final_residual",
                "latest_time",
                "converged",
            )
            if status.get(key) not in (None, "", [], {})
        }
    keys = (
        "status",
        "converged",
        "reason",
        "recommended_action",
        "residual_threshold",
        "max_latest_initial_residual",
        "max_latest_continuity_error",
        "latest_continuity",
        "record_count",
        "log_path",
        "output_path",
        "residual_trend",
        "residual_plateau",
        "window_size",
        "relative_improvement",
        "previous_mean_residual",
        "current_mean_residual",
    )
    compact = {key: value.get(key) for key in keys if value.get(key) not in (None, "", [], {})}
    if compact_fields:
        compact["field_status"] = compact_fields
    return compact


def _compact_postprocess_history_item(item: dict[str, Any]) -> dict[str, Any]:
    series = [
        {
            key: series_item.get(key)
            for key in (
                "series_id",
                "quantity",
                "rmse",
                "mean_abs_relative_error",
                "bias_direction",
                "bias_percent",
                "actual_range",
                "reference_range",
            )
            if isinstance(series_item, dict) and series_item.get(key) not in (None, "", [], {})
        }
        for series_item in (item.get("series") or [])
        if isinstance(series_item, dict)
    ][:6]
    keys = (
        "solver_attempt",
        "solver_status",
        "last_time",
        "comparison_status",
        "summary",
        "quality_mode",
        "convergence_status",
        "converged",
        "max_latest_initial_residual",
        "latest_continuity",
    )
    compact = {key: item.get(key) for key in keys if item.get(key) not in (None, "", [], {})}
    if series:
        compact["series"] = series
    return compact


def _compact_postprocess_feedback_item(item: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "type",
        "failure_class",
        "series_id",
        "metric",
        "quantity",
        "message",
        "reason",
        "bias_direction",
        "bias_percent",
        "shape_label",
        "constant_like_actual",
        "downstream_constant_like_actual",
        "rmse",
        "mean_abs_relative_error",
        "mean_signed_relative_error",
        "actual_range",
        "reference_range",
        "x_range",
        "actual_kind",
        "actual_patch",
        "requested_patch_exists",
        "available_wall_patches",
        "mesh_patch_names",
        "patch_candidates",
        "actual_x_range",
        "reference_x_range",
        "normalization",
        "recommended_action",
        "repair_scope",
        "repair_focus",
    )
    return {key: item.get(key) for key in keys if item.get(key) not in (None, "", [], {})}


def _compact_postprocess_series_item(item: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "series_id",
        "quantity",
        "status",
        "reason",
        "actual_kind",
        "actual_patch",
        "requested_patch_exists",
        "available_wall_patches",
        "mesh_patch_names",
        "patch_candidates",
        "actual_x_range",
        "reference_x_range",
        "normalization",
        "recommended_action",
        "repair_scope",
        "reference_points",
        "actual_points",
        "paired_points",
        "rmse",
        "mean_abs_relative_error",
        "mean_signed_relative_error",
        "actual_range",
        "reference_range",
        "x_range",
        "bias",
        "shape",
    )
    return {key: item.get(key) for key in keys if item.get(key) not in (None, "", [], {})}


def _external_repair_memory_evidence(execution_artifacts: dict[str, Any]) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    memory = external.get("repair_memory")
    if not isinstance(memory, dict):
        return None
    compact: dict[str, Any] = {
        "schema": memory.get("schema"),
        "current_attempt": memory.get("current_attempt"),
        "best_attempt": _compact_memory_attempt(memory.get("best_attempt")),
        "current_attempt_summary": _compact_memory_attempt(memory.get("current_attempt_summary")),
        "last_repair": _compact_memory_repair(memory.get("last_repair")),
        "recommendation": memory.get("recommendation") if isinstance(memory.get("recommendation"), dict) else None,
        "instructions": [
            str(item)
            for item in (memory.get("instructions") or [])
            if isinstance(item, str)
        ][:6],
    }
    attempts = memory.get("attempts")
    if isinstance(attempts, list):
        compact["attempts"] = [_compact_memory_attempt(item) for item in attempts[-6:] if isinstance(item, dict)]
    transitions = memory.get("transitions")
    if isinstance(transitions, list):
        compact["transitions"] = [
            _compact_memory_transition(item)
            for item in transitions[-5:]
            if isinstance(item, dict)
        ]
    if not any(value not in (None, [], {}) for value in compact.values()):
        return None
    return compact


def _external_repair_resubmission_feedback(execution_artifacts: dict[str, Any]) -> list[dict[str, Any]] | None:
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        return None
    feedback = external.get("repair_resubmission_feedback")
    if not isinstance(feedback, list):
        return None
    compact: list[dict[str, Any]] = []
    for item in feedback[-5:]:
        if not isinstance(item, dict):
            continue
        artifacts = item.get("artifacts") if isinstance(item.get("artifacts"), dict) else {}
        compact.append(
            {
                "resubmission": item.get("resubmission"),
                "remaining": item.get("remaining"),
                "previous_plan_diagnosis": artifacts.get("previous_plan_diagnosis"),
                "previous_plan_tools": artifacts.get("previous_plan_tools"),
                "failed_tools": artifacts.get("failed_tools"),
                "diagnostics": item.get("diagnostics"),
            }
        )
    return compact or None


def _compact_memory_attempt(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    metrics = value.get("run_metrics") if isinstance(value.get("run_metrics"), dict) else {}
    error = value.get("error") if isinstance(value.get("error"), dict) else {}
    return {
        "attempt": value.get("attempt"),
        "status": value.get("status"),
        "solver": value.get("solver"),
        "run_metrics": {
            key: metrics.get(key)
            for key in (
                "status",
                "solver_step_count",
                "last_time",
                "score",
                "pressure_stress_count",
                "max_continuity_error",
                "diagnostic_types",
            )
            if key in metrics
        },
        "error": {
            key: error.get(key)
            for key in ("signature", "diagnostic_types", "last_nonempty_line", "tail_excerpt")
            if key in error
        },
    }


def _compact_memory_transition(value: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value.get(key)
        for key in (
            "from_attempt",
            "to_attempt",
            "before_status",
            "after_status",
            "before_steps",
            "after_steps",
            "before_signature",
            "after_signature",
            "value_evidence",
            "value",
            "decision",
            "reason",
        )
        if key in value
    }


def _compact_memory_repair(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {
        key: value.get(key)
        for key in ("repair_attempt", "status", "diagnosis", "tool_names", "touched_files")
        if key in value
    }


def _boundary_condition_health_evidence(case_path: Path, signatures: list[FailureSignature]) -> dict[str, Any] | None:
    if not any(signature.error_type == "numerical_instability" for signature in signatures):
        return None
    result = inspect_boundary_condition_health(case_path)
    if result.status != "success":
        return {"status": result.status, "diagnostics": result.diagnostics}
    return {
        "status": result.status,
        "risk_count": result.artifacts.get("risk_count"),
        "risks": result.artifacts.get("risks", []),
        "patch_roles": result.artifacts.get("patch_roles", {}),
    }


def _phase_mean_velocity_evidence(
    static_validation: MCPResult | None,
    signatures: list[FailureSignature],
) -> dict[str, Any] | None:
    findings: list[dict[str, Any]] = []
    raw_findings: list[Any] = []
    if static_validation is not None:
        raw_findings.extend(static_validation.artifacts.get("findings") or [])
        raw_findings.extend(static_validation.diagnostics or [])
    for item in raw_findings:
        try:
            finding = item if isinstance(item, ValidationFinding) else ValidationFinding.model_validate(item)
        except Exception:
            continue
        if finding.type not in {"phase_mean_velocity_alpha_missing", "phase_mean_velocity_zero_alpha_risk"}:
            continue
        findings.append(
            {
                "type": finding.type,
                "file": finding.file,
                "location": finding.location,
                "patch": finding.evidence.get("patch") if isinstance(finding.evidence, dict) else None,
                "alpha": finding.evidence.get("alpha") if isinstance(finding.evidence, dict) else None,
                "message": finding.message,
            }
        )
    for signature in signatures:
        if signature.error_type not in {"phase_mean_velocity_alpha_missing", "phase_mean_velocity_zero_alpha_risk"}:
            continue
        findings.append(
            {
                "type": signature.error_type,
                "file": "0/U" if "0/U" in signature.mentioned_files else (signature.mentioned_files[0] if signature.mentioned_files else None),
                "location": signature.error_location,
                "patch": signature.evidence.get("patch"),
                "alpha": signature.evidence.get("alpha"),
                "message": signature.log_patterns[0] if signature.log_patterns else None,
            }
        )
    if not findings:
        return None
    return {
        "status": "phase_mean_velocity_static_risk",
        "findings": findings,
        "safe_repair_scope": "Only the named 0/U boundaryField patch with type outletPhaseMeanVelocity.",
        "recommended_mcp_action": {
            "tool_name": "patch_boundary_field",
            "arguments": {
                "field_relative_path": "0/U",
                "patch_body": "type            zeroGradient;",
            },
        },
        "anti_conditions": ["nonzero referenced alpha field", "ordinary outlet/inletOutlet patches"],
    }


def _control_dict_function_evidence(case_path: Path, signatures: list[FailureSignature]) -> dict[str, Any] | None:
    if not any(
        signature.error_type.startswith("function_object_") or "system/controlDict" in signature.mentioned_files
        for signature in signatures
    ):
        return None
    result = inspect_control_dict_functions(case_path)
    if result.status != "success":
        return {"status": result.status, "diagnostics": result.diagnostics}
    artifacts = dict(result.artifacts)
    objects = artifacts.get("function_objects") or []
    sampled_by_object = [
        {
            "name": item.get("name"),
            "source_relative_path": item.get("source_relative_path"),
            "type": item.get("type"),
            "subRegion": item.get("subRegion"),
            "name_entry": item.get("name_entry"),
            "sampled_references": item.get("sampled_references"),
        }
        for item in objects
        if item.get("sampled_references")
    ]
    return {
        "status": result.status,
        "function_object_count": artifacts.get("function_object_count"),
        "sampled_references": artifacts.get("sampled_references", []),
        "sampled_function_objects": sampled_by_object,
        "include_files": artifacts.get("include_files", []),
    }


def _skill_payload(skill_record: SkillRecord, *, context_role: str | None = None) -> dict[str, Any]:
    payload = {
        "metadata": skill_record.metadata,
        "skill_md": skill_record.semantic_doc,
        "key_yaml": skill_record.key,
        "policy_yaml": skill_record.policy,
        "mcp_yaml": skill_record.mcp,
        "validation_yaml": skill_record.validation,
    }
    if context_role:
        payload["context_role"] = context_role
    return payload


def _ensure_raise_field_relaxation_targets(arguments: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    if _has_relaxation_targets(arguments):
        return arguments
    updated = dict(arguments)
    updated["field_relaxations"] = {"p": 0.4}
    updated["equation_relaxations"] = {"U": 0.4, "nuTilda": 0.7}
    warnings.append(
        "Added default raise_field_relaxation_factors targets because the LLM plan selected the tool without "
        "field_relaxations or equation_relaxations."
    )
    return updated


def _has_relaxation_targets(arguments: dict[str, Any]) -> bool:
    return _non_empty_relaxation_map(arguments.get("field_relaxations")) or _non_empty_relaxation_map(
        arguments.get("equation_relaxations")
    )


def _non_empty_relaxation_map(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    return any(str(key).strip() for key in value)


def _normalize_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(arguments)
    _rename_argument(normalized, "file_path", "relative_path")
    _rename_argument(normalized, "path", "relative_path")
    if tool_name == "patch_dictionary_block":
        _rename_argument(normalized, "block_path", "block_name")
        _rename_argument(normalized, "content", "block_body")
        _rename_argument(normalized, "body", "block_body")
        _normalize_nested_dictionary_file_path(normalized, "block_name")
        if "block_body" in normalized:
            block_body = _strip_outer_braces(_to_openfoam_block_body(normalized["block_body"]))
            if normalized.get("block_name"):
                block_name = str(normalized["block_name"])
                block_body = strip_redundant_named_block_body(block_name, block_body)
                block_body = strip_redundant_named_block_body(block_name.rsplit("/", 1)[-1], block_body)
            normalized["block_body"] = block_body
    elif tool_name == "remove_dictionary_block":
        _rename_argument(normalized, "block_path", "block_name")
        _rename_argument(normalized, "name", "block_name")
    elif tool_name == "patch_dictionary_entry":
        _rename_argument(normalized, "entry", "key")
        _rename_argument(normalized, "content", "value")
        _normalize_nested_dictionary_file_path(normalized, "key")
    elif tool_name == "patch_boundary_field":
        if "field_relative_path" not in normalized and "relative_path" in normalized:
            normalized["field_relative_path"] = normalized.pop("relative_path")
        _rename_argument(normalized, "content", "patch_body")
        _rename_argument(normalized, "body", "patch_body")
        if "patch_body" in normalized:
            normalized["patch_body"] = _to_openfoam_block_body(normalized["patch_body"])
    elif tool_name == "remove_boundary_patch_entry":
        if "field_relative_path" not in normalized and "relative_path" in normalized:
            normalized["field_relative_path"] = normalized.pop("relative_path")
        _rename_argument(normalized, "key", "entry_name")
        _rename_argument(normalized, "entry", "entry_name")
    elif tool_name == "create_field_file":
        if "boundaryField" in normalized and "boundary_field" not in normalized:
            normalized["boundary_field"] = normalized.pop("boundaryField")
        if "boundary_field" in normalized and isinstance(normalized["boundary_field"], str):
            normalized["boundary_field"] = _parse_boundary_field_body(normalized["boundary_field"])
        if "boundary_field" in normalized and isinstance(normalized["boundary_field"], list):
            normalized["boundary_field"] = _parse_boundary_field_list(normalized["boundary_field"])
        if "boundary_field" in normalized and isinstance(normalized["boundary_field"], dict):
            if "boundaryField" in normalized["boundary_field"]:
                normalized["boundary_field"] = _parse_boundary_field_body(
                    str(normalized["boundary_field"]["boundaryField"])
                )
            normalized["boundary_field"].pop("FoamFile", None)
            normalized["boundary_field"] = {
                str(patch): _to_openfoam_block_body(body, indent=0).strip()
                for patch, body in normalized["boundary_field"].items()
            }
    elif tool_name == "find_reference_field_file":
        _rename_argument(normalized, "field", "field_name")
        _rename_argument(normalized, "missing_field", "field_name")
        _rename_argument(normalized, "reference_case_path", "source_case_path")
        _rename_argument(normalized, "source_case", "source_case_path")
    elif tool_name == "copy_field_file_from_reference":
        _rename_argument(normalized, "source_file", "reference_file")
        _rename_argument(normalized, "reference_path", "reference_file")
        _rename_argument(normalized, "candidate_file", "reference_file")
        _rename_argument(normalized, "relative_path", "target_relative_path")
        _rename_argument(normalized, "target_path", "target_relative_path")

    allowed = TOOL_ARGUMENT_NAMES.get(tool_name)
    if allowed is None:
        return normalized
    return {key: value for key, value in normalized.items() if key in allowed}


def _rename_argument(arguments: dict[str, Any], old: str, new: str) -> None:
    if old in arguments and new not in arguments:
        arguments[new] = arguments.pop(old)


def _normalize_nested_dictionary_file_path(arguments: dict[str, Any], target_key: str) -> None:
    relative_path = str(arguments.get("relative_path") or "").replace("\\", "/").strip("/")
    for root in ("system/fvSchemes", "system/fvSolution"):
        prefix = f"{root}/"
        if not relative_path.startswith(prefix):
            continue
        nested = relative_path[len(prefix) :].strip("/")
        if not nested:
            return
        arguments["relative_path"] = root
        existing = str(arguments.get(target_key) or "").strip("/")
        if existing.startswith(f"{nested}/"):
            return
        arguments[target_key] = f"{nested}/{existing}" if existing else nested
        return


def _to_openfoam_block_body(value: Any, *, indent: int = 4) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        lines: list[str] = []
        pad = " " * indent
        for key, item in value.items():
            if isinstance(item, dict):
                lines.append(f"{pad}{key}")
                lines.append(f"{pad}{{")
                body = _to_openfoam_block_body(item, indent=indent + 4)
                if body:
                    lines.extend(body.splitlines())
                lines.append(f"{pad}}}")
            else:
                lines.append(f"{pad}{key:<15} {_format_openfoam_value(item)};")
        return "\n".join(lines)
    return str(value)


def _format_openfoam_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return str(value)


def _strip_outer_braces(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return text
    depth = 0
    for index, char in enumerate(stripped):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and index != len(stripped) - 1:
                return text
    return stripped[1:-1].strip()


def _parse_boundary_field_body(text: str) -> dict[str, str]:
    boundary = find_named_block(text, "boundaryField")
    if boundary:
        text = boundary.body
    parsed: dict[str, str] = {}
    for block in named_blocks(text):
        if block.name in {"FoamFile", "boundaryField"}:
            continue
        parsed[block.name] = block.body.strip()
    if parsed:
        return parsed
    return {"defaultPatch": text.strip()}


def _parse_boundary_field_list(items: list[Any]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        patch_name = item.get("patch_name") or item.get("name") or item.get("patch")
        patch_body = item.get("patch_body") or item.get("body") or item.get("content")
        if patch_name and patch_body is not None:
            parsed[str(patch_name)] = _to_openfoam_block_body(patch_body, indent=0).strip()
    return parsed


def _relevant_file_snapshots(case_path: Path, signature: FailureSignature) -> dict[str, str]:
    rel_paths = set()
    for file_name in signature.mentioned_files:
        rel = _case_relative_path(case_path, file_name)
        if rel:
            rel_paths.add(rel)
    if signature.error_location:
        rel = _case_relative_path(case_path, signature.error_location)
        if rel:
            rel_paths.add(rel)
    rel_paths.update(["system/controlDict", "system/fvSchemes", "system/fvSolution"])
    snapshots: dict[str, str] = {}
    for rel in sorted(rel_paths):
        path = case_path / rel
        if path.is_file():
            snapshots[rel] = read_text(path)[:4000]
    include_dir = case_path / "0" / "include"
    if include_dir.is_dir():
        for path in sorted(include_dir.iterdir()):
            if path.is_file():
                snapshots[path.relative_to(case_path).as_posix()] = read_text(path)[:4000]
    return snapshots


def _relevant_file_snapshots_for_generic_repair(
    case_path: Path,
    signatures: list[FailureSignature],
) -> dict[str, str]:
    rel_paths = {
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "system/finite-area/faMeshDefinition",
        "system/finite-area/faSchemes",
        "system/finite-area/faSolution",
        "constant/transportProperties",
        "constant/turbulenceProperties",
        "constant/polyMesh/boundary",
    }
    for signature in signatures:
        for file_name in signature.mentioned_files:
            rel = _case_relative_path(case_path, file_name)
            if rel:
                rel_paths.add(rel)
        if signature.error_location:
            rel = _case_relative_path(case_path, signature.error_location)
            if rel:
                rel_paths.add(rel)
    zero_dir = case_path / "0"
    if zero_dir.is_dir():
        for field_file in sorted(path for path in zero_dir.iterdir() if path.is_file()):
            if _is_backup_or_sidecar_file(field_file):
                continue
            rel_paths.add(f"0/{field_file.name}")
        include_dir = zero_dir / "include"
        if include_dir.is_dir():
            for include_file in sorted(path for path in include_dir.iterdir() if path.is_file()):
                if _is_backup_or_sidecar_file(include_file):
                    continue
                rel_paths.add(include_file.relative_to(case_path).as_posix())
    snapshots: dict[str, str] = {}
    for rel in sorted(rel_paths):
        path = case_path / rel
        if path.is_file():
            snapshots[rel] = read_text(path)[:6000]
    return snapshots


def _is_backup_or_sidecar_file(path: Path) -> bool:
    name = path.name.lower()
    return (
        name.endswith(".bak")
        or name.endswith(".orig")
        or name.endswith(".old")
        or name.endswith(".tmp")
        or name.endswith("~")
    )


def _case_relative_path(case_path: Path, value: str) -> str | None:
    normalized = str(value).replace("\\", "/").strip().strip('"')
    if normalized.startswith(("system/", "constant/", "0/")):
        return normalized.split(" at line ", 1)[0]
    case_normalized = str(case_path.resolve()).replace("\\", "/")
    if normalized.startswith(case_normalized + "/"):
        return normalized[len(case_normalized) + 1 :].split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return None


def _mcp_result_summary(result: MCPResult | None) -> dict[str, Any] | None:
    if result is None:
        return None
    artifacts = result.artifacts
    return {
        "tool_name": result.tool_name,
        "status": result.status,
        "diagnostics": result.diagnostics[:8],
        "artifacts": _summarize_artifacts(artifacts),
        "log": result.log[-1200:] if result.log else None,
    }


def _summarize_artifacts(artifacts: dict[str, Any]) -> dict[str, Any]:
    summarized: dict[str, Any] = {}
    for key, value in artifacts.items():
        if key in {"content", "raw", "stdout", "stderr"}:
            summarized[key] = str(value)[-1200:]
        elif key == "failure_signatures" and isinstance(value, list):
            summarized[key] = value[:6]
        elif key == "findings" and isinstance(value, list):
            summarized[key] = value[:12]
        elif key == "tail":
            summarized[key] = str(value)[-2000:]
        else:
            summarized[key] = value
    return summarized


def _latest_analysis_tail(results: list[MCPResult]) -> str:
    for result in reversed(results):
        tail = result.artifacts.get("tail")
        if tail:
            return str(tail)
        log = result.log
        if log:
            return log
    return ""


def _first_solver(signatures: list[FailureSignature]) -> str | None:
    for signature in signatures:
        if signature.solver:
            return signature.solver
    return None


def _reference_field_evidence(
    execution_artifacts: dict[str, Any],
    signatures: list[FailureSignature],
) -> dict[str, Any] | None:
    external = execution_artifacts.get("external_repair_evidence")
    if not isinstance(external, dict):
        external = {}
    injection = external.get("injection")
    if not isinstance(injection, dict):
        injection = {}
    field_name = injection.get("field_name") or _missing_field_name_from_signatures(signatures)
    source_case_path = injection.get("source_case_path") or external.get("source_case_path")
    source_file = injection.get("source_file")
    removed_file = injection.get("removed_file")
    if not any([field_name, source_case_path, source_file, removed_file]):
        return None
    evidence: dict[str, Any] = {
        "field_name": field_name,
        "source_case_path": source_case_path,
        "source_file": source_file,
        "removed_file": removed_file,
        "injected_files": external.get("injected_files"),
        "source": "external_repair_evidence" if external else "failure_signature",
    }
    return {key: value for key, value in evidence.items() if value not in (None, [], {})}


def _reference_dimension_mismatch_evidence(
    case_path: Path,
    reference_field_evidence: dict[str, Any] | None,
    signatures: list[FailureSignature],
) -> dict[str, Any] | None:
    source_case_path = (
        reference_field_evidence.get("source_case_path")
        if isinstance(reference_field_evidence, dict)
        else None
    )
    if not source_case_path:
        return None
    source_root = Path(str(source_case_path))
    if not source_root.is_dir():
        return None
    candidates: list[dict[str, Any]] = []
    for signature in signatures:
        if signature.error_type != "field_dimension_mismatch":
            continue
        found = str(signature.evidence.get("found_dimensions") or "").strip()
        expected = str(signature.evidence.get("expected_dimensions") or "").strip()
        if not found or not expected:
            continue
        for field_path in sorted((case_path / "0").glob("*")):
            if not field_path.is_file() or field_path.name.endswith(".bak"):
                continue
            current_dimensions = _field_dimensions(field_path)
            if current_dimensions != found:
                continue
            reference_file = _same_field_reference_with_dimensions(source_root, field_path.name, expected)
            if reference_file is None:
                continue
            candidates.append(
                {
                    "field_name": field_path.name,
                    "current_file": f"0/{field_path.name}",
                    "current_dimensions": current_dimensions,
                    "expected_dimensions": expected,
                    "reference_file": str(reference_file),
                    "repair_preference": "copy_same_field_from_selected_reference_then_reconcile_boundary",
                }
            )
    if not candidates:
        return None
    evidence: dict[str, Any] = {"dimension_candidates": candidates[:6]}
    if len(candidates) == 1:
        evidence["field_name"] = candidates[0]["field_name"]
        evidence["source_file"] = candidates[0]["reference_file"]
    return evidence


def _same_field_reference_with_dimensions(source_root: Path, field_name: str, dimensions: str) -> Path | None:
    for dirname in ("0", "0.orig", "0.org", "0.original", "0.bak"):
        candidate = source_root / dirname / field_name
        if candidate.is_file() and _field_dimensions(candidate) == dimensions:
            return candidate
    return None


def _field_dimensions(path: Path) -> str | None:
    try:
        text = read_text(path)
    except OSError:
        return None
    match = re.search(r"(?m)^\s*dimensions\s+(\[[^\]]+\])\s*;", text)
    return match.group(1).strip() if match else None


def _missing_field_name_from_signatures(signatures: list[FailureSignature]) -> str | None:
    for signature in signatures:
        if signature.error_type not in {"missing_file", "missing_field_file"}:
            continue
        candidates = [*signature.mentioned_files]
        if signature.error_location:
            candidates.append(signature.error_location)
        for candidate in candidates:
            rel = _case_relative_path(Path("."), str(candidate))
            if rel and rel.startswith("0/"):
                return rel.split("/", 1)[1].split(":", 1)[0].strip()
            text = str(candidate).replace("\\", "/")
            for marker in ("/0/", "0/"):
                if marker in text:
                    return text.split(marker, 1)[1].split("/", 1)[0].split(":", 1)[0].strip()
    return None


def _tool_catalog(allowed_tools: set[str]) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": str(schema.get("description", "")),
            "required": list(schema.get("required", [])),
        }
        for name, schema in sorted(OPENFOAM_MCP_TOOLS.items())
        if name in allowed_tools
    ]


def _solver_family_guidance(
    solver: str | None,
    signatures: list[FailureSignature],
    relevant_case_files: dict[str, str],
) -> list[dict[str, Any]]:
    guidance: list[dict[str, Any]] = []
    solver_name = str(solver or "").strip()
    error_types = {signature.error_type for signature in signatures}
    signature_files = {
        rel
        for signature in signatures
        for value in [*signature.mentioned_files, signature.error_location or ""]
        if (rel := _case_relative_path(Path("."), str(value)))
    }
    if solver_name == "sonicFoam" and (
        "missing_fvsolution_entry" in error_types or "system/fvSolution" in signature_files
    ):
        guidance.append(
            {
                "solver": "sonicFoam",
                "file": "system/fvSolution",
                "target": "solvers",
                "instruction": (
                    "For missing sonicFoam solver entries, patch the whole solvers block once. "
                    "Prefer wildcard entries that cover final-iteration names instead of adding "
                    "rho, UFinal, eFinal, pFinal one by one. Do not add separate Final blocks "
                    "when p.*, (U|e).*, and rho.* already cover them. Avoid $p references unless "
                    "the referenced block is guaranteed to be defined earlier in the same dictionary."
                ),
                "recommended_entries": {
                    "p.*": "pressure solver settings covering p and pFinal",
                    "(U|e).*": "velocity and sensible-internal-energy solver settings covering UFinal and eFinal",
                    "rho.*": "density solver settings covering rhoFinal",
                },
                "safe_block_body": (
                    "\"p.*\"\n"
                    "{\n"
                    "    solver          smoothSolver;\n"
                    "    smoother        symGaussSeidel;\n"
                    "    tolerance       1e-06;\n"
                    "    relTol          0;\n"
                    "}\n\n"
                    "\"(U|e).*\"\n"
                    "{\n"
                    "    solver          smoothSolver;\n"
                    "    smoother        symGaussSeidel;\n"
                    "    tolerance       1e-05;\n"
                    "    relTol          0;\n"
                    "}\n\n"
                    "\"rho.*\"\n"
                    "{\n"
                    "    solver          PCG;\n"
                    "    preconditioner  DIC;\n"
                    "    tolerance       1e-05;\n"
                    "    relTol          0;\n"
                    "}"
                ),
                "avoid": ["single-entry repairs that only add the first missing field from the log"],
            }
        )
    if solver_name == "sonicFoam" and (
        "missing_fvschemes_entry" in error_types or "system/fvSchemes" in signature_files
    ):
        guidance.append(
            {
                "solver": "sonicFoam",
                "file": "system/fvSchemes",
                "target": "divSchemes",
                "instruction": (
                    "For missing sonicFoam divSchemes, patch divSchemes once with the coupled "
                    "compressible entries used during startup and the first PIMPLE loop."
                ),
                "recommended_entries": [
                    "default",
                    "div(phi,U)",
                    "div(phid,p)",
                    "div(phi,e)",
                    "div(phi,K)",
                    "div(phiv,p)",
                    "div(((rho*nuEff)*dev2(T(grad(U)))))",
                ],
                "avoid": ["waiting for the next missing div(phi,K) or viscous-stress entry"],
            }
        )
    if solver_name in {"pimpleFoam", "simpleFoam"} and (
        "missing_fvschemes_entry" in error_types or "system/fvSchemes" in signature_files
    ):
        guidance.append(
            {
                "solver": solver_name,
                "file": "system/fvSchemes",
                "target": "divSchemes",
                "instruction": (
                    "For incompressible fvSchemes/divSchemes repairs, keep default none and patch the "
                    "specific missing convection or viscous-stress entry inside divSchemes. Do not create "
                    "a top-level block named like div((nuEff*dev2(T(grad(U)))))."
                ),
                "recommended_entries": [
                    "default",
                    "div(phi,U)",
                    "div((nuEff*dev2(T(grad(U)))))",
                ],
                "recommended_values": {
                    "default": "none",
                    "div(phi,U)": "Gauss linear",
                    "div((nuEff*dev2(T(grad(U)))))": "Gauss linear",
                },
            }
        )
    if solver_name == "pimpleFoam" and (
        "missing_fvsolution_entry" in error_types or "system/fvSolution" in signature_files
    ):
        guidance.append(
            {
                "solver": "pimpleFoam",
                "file": "system/fvSolution",
                "target": "solvers",
                "instruction": (
                    "When interfaceTrackingFvMesh or velocityLaplacian motion exposes a missing cellMotionU "
                    "solver entry, patch solvers once for cellMotionU/cellMotionUFinal and for existing 0/p "
                    "and 0/U fields if they are absent. Avoid one-entry repairs that reveal U after cellMotionU."
                ),
                "recommended_entries": ["p", "pFinal", "U", "UFinal", "(cellMotionU|cellMotionUFinal)"],
            }
        )
    if solver_name == "interFoam" and (
        "missing_fvsolution_entry" in error_types or "system/fvSolution" in signature_files
    ):
        guidance.append(
            {
                "solver": "interFoam",
                "file": "system/fvSolution",
                "target": "solvers",
                "instruction": (
                    "For interFoam fvSolution/solvers repairs, patch the coupled alpha, pressure, "
                    "pressure-correction, and velocity solver family in one update. Do not add only "
                    "alpha.water and wait for alpha.waterFinal or p_rghFinal to fail next."
                ),
                "recommended_entries": [
                    "alpha.water",
                    "alpha.waterFinal",
                    "pcorr",
                    "pcorrFinal",
                    "p_rgh",
                    "p_rghFinal",
                    "U",
                    "UFinal",
                ],
                "avoid": ["single-entry repairs that reveal alpha.waterFinal, p_rghFinal, or UFinal later"],
            }
        )
    if solver_name == "sonicFoam" and "missing_file" in error_types:
        guidance.append(
            {
                "solver": "sonicFoam",
                "file": "0/*",
                "target": "compressible_initial_fields",
                "instruction": (
                    "Do not invent compressible initial or boundary values for missing U, p, T, or e fields. "
                    "Use an existing same-field time directory, a reference case, or explicit user evidence. "
                    "If no such evidence exists, return no edit with a warning instead of creating a physically guessed field."
                ),
                "unsafe_without_evidence": ["0/U", "0/p", "0/T", "0/e"],
                "avoid": ["defaulting sonicFoam U to zero or guessed Mach values", "guessing internal energy from generic constants"],
            }
        )
    if (
        "missing_file" in error_types
        or "missing_initial_field_from_solver_entry" in error_types
    ) and (
        any(str(item).startswith("0/") for item in signature_files)
        or "missing_initial_field_from_solver_entry" in error_types
    ):
        guidance.append(
            {
                "file": "0/*",
                "target": "missing_initial_field",
                "instruction": (
                    "For a missing initial field, first use find_reference_field_file with the selected reference/source case "
                    "or same-case time directories. Prefer copy_field_file_from_reference followed by "
                    "reconcile_boundary_fields when same-field evidence exists. If no same-field evidence exists, create a "
                    "field only when dimensions, class, internalField, and boundaryField are all supported by current case "
                    "files, explicit user requirements, solver-family documentation, or a retrieved repair skill that "
                    "delegates the value calculation to an MCP tool. Do not invent physical values."
                ),
                "recommended_tools": [
                    "initialize_bounded_thermo_startup_fields",
                    "find_reference_field_file",
                    "copy_field_file_from_reference",
                    "reconcile_boundary_fields",
                    "create_field_file",
                    "validate_case_static",
                ],
                "avoid": [
                    "creating pressure, temperature, velocity, turbulence, or phase fields from generic defaults",
                    "fixing one missing field while ignoring other fields implied by the same solver family",
                ],
            }
        )
    if "invalid_internal_field_syntax" in error_types:
        guidance.append(
            {
                "file": "0/*",
                "target": "internalField",
                "instruction": (
                    "This is a syntax repair, not a physical-value repair. Preserve the existing scalar/vector/list value "
                    "and patch only internalField so it starts with uniform or nonuniform as required by OpenFOAM. "
                    "Do not change dimensions, boundaryField, or the numerical value unless separate evidence requires it."
                ),
                "recommended_tools": ["patch_dictionary_entry", "validate_case_static"],
                "avoid": ["rewriting the full field file", "changing the field magnitude while fixing syntax"],
            }
        )
    if "field_dimension_mismatch" in error_types:
        guidance.append(
            {
                "file": "0/* or constant/*",
                "target": "dimensions",
                "instruction": (
                    "Treat dimension mismatch as an evidence problem. Read the failing file and any same-field reference "
                    "candidate before editing. For 0/* fields, use same-field reference/source evidence or current solver "
                    "documentation-style evidence; for fvOptions or model dictionaries, patch only the dimensioned entry "
                    "named in the log. Never infer p or p_rgh dimensions from the field name alone, because pressure "
                    "dimensions differ across incompressible, multiphase, buoyant, and compressible solvers."
                ),
                "recommended_tools": [
                    "read_openfoam_file",
                    "find_reference_field_file",
                    "patch_dictionary_entry",
                    "validate_case_static",
                ],
                "avoid": [
                    "blindly converting all pressure-like fields to [0 2 -2 0 0 0 0]",
                    "blindly converting all pressure-like fields to [1 -1 -2 0 0 0 0]",
                    "rewriting unrelated fields after a dimension mismatch",
                ],
            }
        )
    if "missing_fa_mesh" in error_types:
        guidance.append(
            {
                "file": "constant/finite-area/faMesh/faceLabels",
                "target": "finite_area_mesh_generation",
                "instruction": (
                    "This is a generated finite-area mesh artifact. Run the OpenFOAM utility makeFaMesh "
                    "using run_openfoam_utility before re-running the solver. Do not create or copy "
                    "faceLabels by hand unless there is an explicit generated reference artifact."
                ),
                "recommended_tool": "run_openfoam_utility",
                "recommended_arguments": {"utility": "makeFaMesh"},
                "avoid": ["write_openfoam_file for constant/faMesh/faceLabels", "copying nonexistent faceLabels from a tutorial source"],
            }
        )
    return guidance


def _runtime_risk_guidance(
    signatures: list[FailureSignature],
    execution_artifacts: dict[str, Any],
    log_tail: str,
) -> list[dict[str, Any]]:
    guidance: list[dict[str, Any]] = []
    error_types = {signature.error_type for signature in signatures}
    patterns = " ".join(
        [
            log_tail,
            " ".join(pattern for signature in signatures for pattern in signature.log_patterns),
            json.dumps(execution_artifacts, ensure_ascii=False),
        ]
    ).lower()
    if (
        "floating_point_exception" in error_types
        or "numerical_instability" in error_types
        or "sigfpe" in patterns
        or " nan" in f" {patterns}"
    ):
        guidance.append(
            {
                "risk": "generic_runtime_numeric_failure",
                "instruction": (
                    "Treat FPE/NaN as a symptom, not a root cause. Inspect thermophysical, initial, "
                    "boundary, discretization, and time-step evidence before editing. Do not invent "
                    "physical values when user/reference evidence is absent."
                ),
                "safe_default": "return no edit with warnings unless a bounded file inconsistency is observable",
            }
        )
    if execution_artifacts.get("timeout_classification") == "progressing":
        guidance.append(
            {
                "risk": "progressing_timeout",
                "instruction": (
                    "A progressing timeout is not automatically a setup error. Prefer increasing timeout "
                    "or reporting progress evidence over changing numerics."
                ),
                "safe_default": "do not modify case files solely because a short timeout elapsed",
            }
        )
    broad_errors = {"foam_fatal_error", "dictionary_parse_error", "wrong_token_type"}
    if error_types & broad_errors:
        guidance.append(
            {
                "risk": "broad_log_signature",
                "instruction": "Use mentioned_files, exact log patterns, and current file content to identify the concrete root cause.",
                "safe_default": "inspect before patching",
            }
        )
    return guidance
