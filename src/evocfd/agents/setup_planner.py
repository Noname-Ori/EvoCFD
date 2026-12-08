from __future__ import annotations

import json
import os
import queue
import threading
from pathlib import Path
from typing import Any, Callable, Protocol

from evocfd.contracts import MCPAction, SetupAgentPlan
from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.field_includes import case_local_include_graph, field_local_include_graph

from .setup_agent import SetupContext


DETERMINISTIC_SETUP_GUARD_SKILL_ID = "base_setup_deterministic_guard_router_v1"
DETERMINISTIC_SETUP_GUARD_MUTATING_TOOLS = {
    "reconcile_boundary_fields",
    "create_field_file",
    "write_openfoam_file",
    "reconcile_perfect_gas_energy_temperature",
    "normalize_fvsolution_solver_blocks",
}


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


ALLOWED_SETUP_TOOLS = {
    "inspect_case",
    "infer_tmr_postprocess_targets",
    "inspect_mesh_boundary",
    "inspect_control_dict_functions",
    "upsert_openfoam_postprocessing",
    "collect_postprocessing_outputs",
    "assess_openfoam_convergence",
    "extract_openfoam_postprocessing_results",
    "compare_postprocessing_results",
    "render_postprocessing_report",
    "render_postprocessing_visualization",
    "inspect_openfoam_dict",
    "sort_poly_mesh_boundary_by_start_face",
    "infer_patch_roles",
    "reconcile_boundary_fields",
    "create_field_file",
    "patch_dictionary_entry",
    "patch_dictionary_block",
    "remove_dictionary_block",
    "remove_missing_zone_fvoptions",
    "ensure_pressure_reference_cell",
    "normalize_control_dict_duplicate_entries",
    "normalize_fvsolution_relaxation_factors_alias",
    "normalize_fvsolution_solver_blocks",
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
    "initialize_bounded_thermo_startup_fields",
    "initialize_positive_thermo_internal_energy",
    "normalize_nonwall_wall_function_patch_types",
    "normalize_turbulence_transport_numerics",
    "apply_komega_sst_rans_template",
    "set_limit_temperature_startup_guard",
    "reconcile_perfect_gas_energy_temperature",
    "patch_boundary_field",
    "write_openfoam_file",
    "validate_openfoam_file_content",
    "validate_fill_scope",
    "validate_case_static",
    "set_solver_smoke_controls",
}

POSTPROCESS_SETUP_TOOLS = {
    "infer_tmr_postprocess_targets",
    "upsert_openfoam_postprocessing",
    "collect_postprocessing_outputs",
    "extract_openfoam_postprocessing_results",
    "compare_postprocessing_results",
    "render_postprocessing_report",
    "render_postprocessing_visualization",
}

PROTECTED_EXISTING_SETUP_WRITE_PATHS = {
    "system/controlDict",
    "system/fvSchemes",
    "system/fvSolution",
    "system/fvOptions",
    "constant/g",
    "constant/dynamicMeshDict",
    "constant/waveProperties",
    "constant/transportProperties",
    "constant/turbulenceProperties",
    "constant/thermophysicalProperties",
    "constant/phaseProperties",
}

REFERENCE_DERIVED_SCOPE_GATED_PATHS = {
    "system/controlDict",
    "system/fvSchemes",
    "system/fvSolution",
    "system/fvOptions",
    "constant/g",
    "constant/dynamicMeshDict",
    "constant/waveProperties",
    "constant/transportProperties",
    "constant/turbulenceProperties",
    "constant/thermophysicalProperties",
    "constant/phaseProperties",
}

SETUP_TOOL_ARGUMENT_NAMES = {
    "inspect_case": {"case_path"},
    "infer_tmr_postprocess_targets": {"case_path", "description", "case_id", "postprocess_requests"},
    "inspect_mesh_boundary": {"case_path"},
    "inspect_control_dict_functions": {"case_path"},
    "upsert_openfoam_postprocessing": {
        "case_path",
        "targets",
        "description",
        "case_id",
        "postprocess_requests",
        "execute_control",
        "write_control",
        "reference_values",
    },
    "collect_postprocessing_outputs": {"case_path"},
    "assess_openfoam_convergence": {
        "case_path",
        "log_path",
        "residual_threshold",
        "required_fields",
        "output_relative_path",
    },
    "extract_openfoam_postprocessing_results": {"case_path", "output_relative_path"},
    "compare_postprocessing_results": {
        "case_path",
        "reference_spec",
        "results_relative_path",
        "output_relative_path",
    },
    "render_postprocessing_report": {
        "case_path",
        "comparison_relative_path",
        "results_relative_path",
        "output_relative_path",
    },
    "render_postprocessing_visualization": {
        "case_path",
        "results_relative_path",
        "comparison_relative_path",
        "convergence_relative_path",
        "output_relative_path",
    },
    "inspect_openfoam_dict": {"case_path", "relative_path"},
    "sort_poly_mesh_boundary_by_start_face": {"case_path"},
    "infer_patch_roles": {"case_path"},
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
    "patch_dictionary_entry": {"case_path", "relative_path", "key", "value"},
    "patch_dictionary_block": {"case_path", "relative_path", "block_name", "block_body"},
    "remove_dictionary_block": {"case_path", "relative_path", "block_name"},
    "remove_missing_zone_fvoptions": {"case_path"},
    "ensure_pressure_reference_cell": {"case_path"},
    "normalize_control_dict_duplicate_entries": {"case_path"},
    "normalize_fvsolution_relaxation_factors_alias": {"case_path"},
    "normalize_fvsolution_solver_blocks": {"case_path"},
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
    "normalize_nonwall_wall_function_patch_types": {"case_path", "field_paths"},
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
    "write_openfoam_file": {"case_path", "relative_path", "content"},
    "validate_openfoam_file_content": {"case_path", "relative_path", "content"},
    "validate_fill_scope": {"case_path"},
    "validate_case_static": {"case_path"},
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
}


def _program_coupling_evidence_enabled() -> bool:
    raw = os.environ.get("EVO_CFD_DISABLE_PROGRAM_COUPLING_EVIDENCE", "")
    return raw.strip().lower() not in {"1", "true", "yes", "on"}


def _base_guideline_mode() -> str:
    raw = os.environ.get("EVO_CFD_BASE_GUIDELINE_MODE", "").strip().lower()
    if raw in {"off", "disabled", "disable", "none"}:
        return "off"
    if raw in {"protocol_only", "protocol-only", "protocols"}:
        return "protocol_only"
    return "full"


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
            "Preserve local include coupling from the reference or existing case.",
            "When an included file owns an entry, patch or write that included file instead of duplicating the entry in the caller.",
            "Use inspect_case, read_openfoam_file, or inspect_openfoam_dict for full include/macro details before risky writes.",
        ],
    }


FLOW_MODEL_SELECTION_SKILL_ID = "setup_rans_model_selection_guidance"
FLOW_MODEL_DECISION_TERMS = {
    "laminar",
    "ras",
    "rans",
    "les",
    "dns",
    "komegasst",
    "k-omega",
    "komega",
    "kepsilon",
    "k-epsilon",
    "spalartallmaras",
    "nutilda",
}
FLOW_MODEL_EVIDENCE_TERMS = {
    "turbulenceproperties",
    "simulationtype",
    "rasmodel",
    "rhosimplefoam",
    "simplefoam",
    "pimplefoam",
    "rhopimplefoam",
    "rhocentralfoam",
    "laminar",
    "rans",
    "ras",
    "les",
    "dns",
    "turbulence",
    "airfoil",
    "wing",
    "jet",
    "nozzle",
    "external",
    "compressible",
    "transonic",
    "supersonic",
}
FLOW_MODEL_PATH_MARKERS = {
    "constant/turbulenceProperties",
    "0/k",
    "0/epsilon",
    "0/omega",
    "0/nut",
    "0/alphat",
}


SYSTEM_PROMPT = """You are the EvoCFD setup agent.
You receive a user CFD requirement, a selected OpenFOAM reference case, inherited assumptions, retrieved setup skills, key reference-derived case files, the current working case files, and available MCP tools.
Return only JSON matching:
{
  "diagnosis": "short explanation of how the case should be generated or adjusted",
  "adopted_setup_skill_ids": ["setup skill ids you intentionally used; empty if none"],
  "request_base_guideline_ids": ["optional base guideline ids needed before planning"],
  "actions": [
    {"tool_name": "MCP tool name", "arguments": {"case_path": "${case_path}", "...": "..."}}
  ],
  "assumptions_used": ["assumption keys used"],
  "warnings": ["missing or ambiguous inputs"]
}
Rules:
- Use only allowed setup MCP tools.
- Never use shell commands or raw filesystem paths outside case_path.
- When existing_case_file_snapshots already contains reference-derived system/constant/0 files, treat the working case as the starting case. Your setup goal is to inspect, preserve, fill missing files, and make the smallest necessary edits.
- Generate initial files with MCP tools only when they are missing from the working case. The reference case is the source for missing file content and inherited defaults.
- reference_file_snapshots are source reference files. existing_case_file_snapshots are the files that already exist in the working case.
- If a file is present in reference_file_snapshots but absent from existing_case_file_snapshots, it still must be created in the working case through an MCP action before validation.
- Use write_openfoam_file for missing OpenFOAM dictionary files such as system/controlDict, system/fvSchemes, system/fvSolution, and constant/*Properties.
- Once a full file already exists in the working case, do not rewrite it with write_openfoam_file unless the file is missing or unreadable. For existing files, modify only the necessary entry, block, field patch, or include file with patch tools.
- Use validate_openfoam_file_content before write_openfoam_file when proposing generated file content.
- Use remove_dictionary_block for inherited optional dictionary blocks that are inconsistent with the current mesh.
- Use remove_missing_zone_fvoptions for inherited system/fvOptions blocks that select cellZones absent from constant/polyMesh/cellZones; it removes all missing-zone option blocks in one bounded pass.
- When validate_case_static reports optional post-processing functionObject defects, use the deterministic static repair skill/tool route before asking for broader setup edits.
- When the user asks for TMR validation quantities or post-processing, first call infer_tmr_postprocess_targets, then use upsert_openfoam_postprocessing only for supported targets. Do not invent force normalization constants or sampling stations.
- If intent.postprocess_requests is non-empty, pass it unchanged to infer_tmr_postprocess_targets and upsert_openfoam_postprocessing. Treat it as the authoritative requested post-processing list.
- Use sort_poly_mesh_boundary_by_start_face when static validation reports mesh_boundary_startface_order. This preserves patch contents and only normalizes boundary block order.
- Use create_field_file for missing 0/<field> files.
- Prefer patch tools only after a file exists.
- Preserve reference settings when the user did not override them.
- In reference-derived mode, setup_edit_scope is the authorization boundary for whole-file rewrites and broad boundary-field edits on existing high-risk files. Small dictionary entry/block patches or block removals are allowed only when they are the smallest necessary response to current mesh/static-validation evidence and must be followed by validate_case_static. Missing files may still be created from reference content.
- Treat boundary_requirements as patch-level user overrides for primary physical boundary fields. Do not use them as permission to rewrite every field's boundaryField.
- If user text and a runnable reference case disagree on pressure or turbulence auxiliary boundary conditions, preserve the reference unless current mesh/runtime evidence proves it is invalid.
- Use retrieved_setup_skills as reusable experience and constraints. Do not blindly replay a skill: current user intent, mesh, and existing files are authoritative.
- If postprocessing_enabled is false, do not call infer_tmr_postprocess_targets, upsert_openfoam_postprocessing, collect_postprocessing_outputs, extract_openfoam_postprocessing_results, compare_postprocessing_results, render_postprocessing_report, or render_postprocessing_visualization, even if the source text mentions validation curves or reference quantities.
- When flow_model_decision_required is present, make the simulationType/model-family decision before writing turbulenceProperties and 0/* turbulence fields. Record the selected family and supporting evidence in diagnosis or assumptions_used. Do not use a fixed model by policy; reason from user intent, reference files, solver family, mesh/patch roles, retrieved setup skill guidance, and static validation expectations.
- When the target is RAS or likely RANS, request or apply the retrieved RANS setup skill before writing turbulenceProperties and 0/* turbulence fields.
- Review base_guideline_protocols as stable process checks that may be followed during setup.
- Review base_guideline_catalog as a list of optional corrective guideline titles only. It is not case-specific evidence, does not grant permission to edit, and must not be listed in adopted_setup_skill_ids.
- If a corrective base guideline looks directly relevant but the catalog title is insufficient, return request_base_guideline_ids with no actions. You will receive only those guideline details in a second turn.
- Runtime evidence, current mesh patches, user intent, and existing/reference files override any base guideline when there is a conflict.
- For guidance setup skills, use their skill_md, policy, forbidden_actions, and validation_protocol to shape the plan.
- For macro setup skills, only reuse actions that are safe for the current case; do not overwrite existing system/0/constant files unless the user/reference evidence explicitly requires it.
- Include a setup skill id in adopted_setup_skill_ids only when it materially shaped your diagnosis or actions. Leave it empty for skills you only inspected and rejected.
- If a field file already appears in reference_file_snapshots under 0/<field>, do not use create_field_file for it unless you explicitly set overwrite true and map all concrete mesh patch names.
- If program_coupling_evidence shows that a case file includes another local file, preserve that coupling. Write or patch the include file that owns the entry rather than duplicating the same patch, initial value, turbulence setting, function object, or dictionary entry in the caller.
- Use normalize_boundary_field_nested_patch_bodies when existing 0/* boundaryField patches have anonymous nested dictionaries; it only flattens syntax and preserves existing patch entries.
- For existing fields, prefer patch_boundary_field for concrete patches or keep inherited reference values.
- Include validation as the last action using validate_case_static.
- If only checking and reconciling is needed, still inspect case, inspect mesh boundary, infer patch roles, reconcile boundary fields, and validate.
- Do not claim the mesh is missing when inspect_case or existing files indicate constant/polyMesh/boundary is present. Inspect mesh boundary before boundary patch edits.
"""


class SetupLLMPlanner:
    def __init__(
        self,
        client: JsonChatClient,
        *,
        profile_callback: Callable[[dict[str, Any], str | None], None] | None = None,
    ) -> None:
        self.client = client
        self.profile_callback = profile_callback
        self.last_payload_profile: dict[str, Any] | None = None
        self.last_retry_reason: str | None = None

    def plan(self, context: SetupContext) -> SetupAgentPlan:
        reference_root = context.reference_source_path or context.case_path
        full_reference_files = _reference_file_snapshots(reference_root, max_chars=None)
        existing_case_files = _case_file_snapshots(context.case_path, max_system_chars=900, max_field_chars=500)
        raw = self._chat_with_profile(context, reference_root, existing_case_files, profile="compact")
        existing_fields = {Path(path).name for path in existing_case_files if path.startswith("0/")}
        plan = _validate_plan(
            raw,
            intent=context.intent,
            existing_fields=existing_fields,
            existing_case_files=existing_case_files,
            reference_files=full_reference_files,
            reference_derived=context.reference is not None or context.reference_source_path is not None,
            available_setup_skill_ids={str(item.get("skill_id")) for item in context.setup_skills},
            available_deterministic_setup_skill_ids={
                str(item.get("skill_id")) for item in context.base_guidelines
            },
            allow_mesh_sort=False,
            allow_postprocessing=context.postprocessing_enabled,
        )
        if _requires_flow_model_decision_revision(
            context,
            plan,
            existing_case_files=existing_case_files,
            reference_files=full_reference_files,
        ):
            self.last_retry_reason = "flow_model_decision_required"
            revised = self._revise_for_flow_model_decision(
                context,
                previous_plan=plan,
                reference_root=reference_root,
                existing_case_files=existing_case_files,
                full_reference_files=full_reference_files,
                existing_fields=existing_fields,
            )
            if not _requires_flow_model_decision_revision(
                context,
                revised,
                existing_case_files=existing_case_files,
                reference_files=full_reference_files,
            ):
                return revised
            revised.warnings.append(
                "Flow-model decision was requested but not explicitly documented after one revision."
            )
            return revised
        return plan

    def revise_after_preflight_failure(
        self,
        context: SetupContext,
        *,
        previous_plan: SetupAgentPlan,
        failed_result: Any,
        executed_results: list[Any],
    ) -> SetupAgentPlan:
        reference_root = context.reference_source_path or context.case_path
        full_reference_files = _reference_file_snapshots(reference_root, max_chars=None)
        existing_case_files = _case_file_snapshots(context.case_path, max_system_chars=900, max_field_chars=500)
        payload = _setup_planning_payload(
            context,
            reference_root,
            existing_case_files=existing_case_files,
            profile="compact",
        )
        payload["payload_profile"] = {**payload["payload_profile"], "name": "revision_compact"}
        payload["revision_request"] = {
            "reason": "validate_openfoam_file_content_failed",
            "instruction": (
                "Revise the setup plan so proposed file content passes validation before writing. "
                "Prefer structured patch tools or create_field_file when only boundary entries need repair."
            ),
            "previous_plan": previous_plan.model_dump(mode="json"),
            "failed_preflight_result": failed_result.model_dump(mode="json"),
            "executed_result_summary": [
                {
                    "tool_name": item.tool_name,
                    "status": item.status,
                    "diagnostic_types": [str(diag.get("type")) for diag in item.diagnostics],
                    "relative_path": item.artifacts.get("relative_path"),
                }
                for item in executed_results[-8:]
            ],
        }
        self.last_payload_profile = payload.get("payload_profile")
        if self.profile_callback and isinstance(self.last_payload_profile, dict):
            self.profile_callback(self.last_payload_profile, "preflight_failed")
        raw = _chat_setup_with_optional_base_guidelines(
            self.client,
            system_prompt=SYSTEM_PROMPT,
            payload=payload,
            base_guidelines=context.base_guidelines,
            temperature=0.0,
        )
        existing_fields = {Path(path).name for path in existing_case_files if path.startswith("0/")}
        return _validate_plan(
            raw,
            intent=context.intent,
            existing_fields=existing_fields,
            existing_case_files=existing_case_files,
            reference_files=full_reference_files,
            reference_derived=context.reference is not None or context.reference_source_path is not None,
            available_setup_skill_ids={str(item.get("skill_id")) for item in context.setup_skills},
            available_deterministic_setup_skill_ids={
                str(item.get("skill_id")) for item in context.base_guidelines
            },
            allow_mesh_sort=False,
            allow_postprocessing=context.postprocessing_enabled,
        )

    def revise_after_static_validation_failure(
        self,
        context: SetupContext,
        *,
        previous_plan: SetupAgentPlan,
        failed_result: Any,
        executed_results: list[Any],
    ) -> SetupAgentPlan:
        reference_root = context.reference_source_path or context.case_path
        full_reference_files = _reference_file_snapshots(reference_root, max_chars=None)
        existing_case_files = _case_file_snapshots(context.case_path, max_system_chars=900, max_field_chars=500)
        payload = _setup_planning_payload(
            context,
            reference_root,
            existing_case_files=existing_case_files,
            profile="compact",
        )
        payload["payload_profile"] = {**payload["payload_profile"], "name": "static_validation_revision_compact"}
        payload["revision_request"] = {
            "reason": "validate_case_static_failed",
            "instruction": (
                "Revise the setup plan with only the additional MCP actions needed to resolve fatal static validation "
                "diagnostics. Use inspect tools when diagnostics recommend them. For optional post-processing "
                "functionObjects with missing sampled surface assets, inspect system/controlDict functions and remove "
                "only the offending functionObject block with remove_dictionary_block. Prefer recommended_removal_actions "
                "when the inspection tool reports them, then validate_case_static. "
                "Do not invent missing STL/surface geometry or physical fields."
            ),
            "previous_plan": previous_plan.model_dump(mode="json"),
            "failed_static_validation": failed_result.model_dump(mode="json"),
            "executed_result_summary": [
                {
                    "tool_name": item.tool_name,
                    "status": item.status,
                    "diagnostic_types": [str(diag.get("type")) for diag in item.diagnostics],
                    "relative_path": item.artifacts.get("relative_path"),
                }
                for item in executed_results[-10:]
            ],
        }
        self.last_payload_profile = payload.get("payload_profile")
        if self.profile_callback and isinstance(self.last_payload_profile, dict):
            self.profile_callback(self.last_payload_profile, "static_validation_failed")
        raw = _chat_setup_with_optional_base_guidelines(
            self.client,
            system_prompt=SYSTEM_PROMPT,
            payload=payload,
            base_guidelines=context.base_guidelines,
            temperature=0.0,
        )
        existing_fields = {Path(path).name for path in existing_case_files if path.startswith("0/")}
        return _validate_plan(
            raw,
            intent=context.intent,
            existing_fields=existing_fields,
            existing_case_files=existing_case_files,
            reference_files=full_reference_files,
            reference_derived=context.reference is not None or context.reference_source_path is not None,
            available_setup_skill_ids={str(item.get("skill_id")) for item in context.setup_skills},
            available_deterministic_setup_skill_ids={
                str(item.get("skill_id")) for item in context.base_guidelines
            },
            allow_mesh_sort=_result_has_diagnostic_type(failed_result, "mesh_boundary_startface_order"),
            allow_postprocessing=context.postprocessing_enabled,
        )

    def _chat_with_profile(
        self,
        context: SetupContext,
        reference_root: Path,
        existing_case_files: dict[str, str],
        *,
        profile: str,
    ) -> dict[str, Any]:
        payload = _setup_planning_payload(
            context,
            reference_root,
            existing_case_files=existing_case_files,
            profile=profile,
        )
        self.last_payload_profile = payload.get("payload_profile")
        if self.profile_callback and isinstance(self.last_payload_profile, dict):
            self.profile_callback(self.last_payload_profile, self.last_retry_reason)
        try:
            return _chat_setup_with_optional_base_guidelines(
                self.client,
                system_prompt=SYSTEM_PROMPT,
                payload=payload,
                base_guidelines=context.base_guidelines,
                temperature=0.0,
            )
        except Exception as exc:
            if profile == "compact" and _looks_like_timeout(exc):
                self.last_retry_reason = type(exc).__name__
                return self._chat_with_profile(
                    context,
                    reference_root,
                    existing_case_files,
                    profile="ultra_compact",
                )
            raise

    def _revise_for_flow_model_decision(
        self,
        context: SetupContext,
        *,
        previous_plan: SetupAgentPlan,
        reference_root: Path,
        existing_case_files: dict[str, str],
        full_reference_files: dict[str, str],
        existing_fields: set[str],
    ) -> SetupAgentPlan:
        payload = _setup_planning_payload(
            context,
            reference_root,
            existing_case_files=existing_case_files,
            profile="compact",
        )
        payload["payload_profile"] = {**payload["payload_profile"], "name": "flow_model_decision_revision_compact"}
        payload["revision_request"] = {
            "reason": "flow_model_decision_required",
            "instruction": (
                "Revise the setup plan to document the simulationType/model-family decision before any action that writes "
                "or patches turbulenceProperties, 0/k, 0/epsilon, 0/omega, 0/nut, or 0/alphat. Do not choose a fixed "
                "model by global policy. Explain the evidence from user intent, reference files, solver family, mesh "
                "patch roles, retrieved setup skills, and validation expectations. Keep actions minimal and validate last."
            ),
            "previous_plan": previous_plan.model_dump(mode="json"),
        }
        self.last_payload_profile = payload.get("payload_profile")
        if self.profile_callback and isinstance(self.last_payload_profile, dict):
            self.profile_callback(self.last_payload_profile, "flow_model_decision_required")
        raw = _chat_setup_with_optional_base_guidelines(
            self.client,
            system_prompt=SYSTEM_PROMPT,
            payload=payload,
            base_guidelines=context.base_guidelines,
            temperature=0.0,
        )
        return _validate_plan(
            raw,
            intent=context.intent,
            existing_fields=existing_fields,
            existing_case_files=existing_case_files,
            reference_files=full_reference_files,
            reference_derived=context.reference is not None or context.reference_source_path is not None,
            available_setup_skill_ids={str(item.get("skill_id")) for item in context.setup_skills},
            available_deterministic_setup_skill_ids={
                str(item.get("skill_id")) for item in context.base_guidelines
            },
            allow_mesh_sort=False,
            allow_postprocessing=context.postprocessing_enabled,
        )


def _requires_flow_model_decision_revision(
    context: SetupContext,
    plan: SetupAgentPlan,
    *,
    existing_case_files: dict[str, str],
    reference_files: dict[str, str],
) -> bool:
    if not _has_flow_model_selection_skill(context):
        return False
    if _plan_documents_flow_model_decision(plan):
        return False
    return _has_flow_model_evidence(context, existing_case_files, reference_files) or _plan_touches_flow_model_paths(plan)


def _has_flow_model_selection_skill(context: SetupContext) -> bool:
    return any(str(item.get("skill_id")) == FLOW_MODEL_SELECTION_SKILL_ID for item in context.setup_skills)


def _plan_documents_flow_model_decision(plan: SetupAgentPlan) -> bool:
    text = " ".join(
        [
            plan.diagnosis,
            " ".join(plan.assumptions_used),
            " ".join(plan.warnings),
        ]
    ).lower()
    return any(term in text for term in FLOW_MODEL_DECISION_TERMS)


def _plan_touches_flow_model_paths(plan: SetupAgentPlan) -> bool:
    for path in _setup_action_touched_paths(plan.actions):
        normalized = Path(path).as_posix()
        if normalized in FLOW_MODEL_PATH_MARKERS:
            return True
    for action in plan.actions:
        field_name = str(action.arguments.get("field_name") or "")
        if field_name and f"0/{field_name}" in FLOW_MODEL_PATH_MARKERS:
            return True
        content = str(action.arguments.get("content") or "")
        if _text_has_any_token(content, FLOW_MODEL_EVIDENCE_TERMS):
            return True
    return False


def _has_flow_model_evidence(
    context: SetupContext,
    existing_case_files: dict[str, str],
    reference_files: dict[str, str],
) -> bool:
    evidence_parts: list[str] = []
    if context.intent is not None:
        evidence_parts.append(json.dumps(context.intent.model_dump(mode="json"), ensure_ascii=False))
    if context.reference is not None:
        evidence_parts.append(json.dumps(context.reference.model_dump(mode="json"), ensure_ascii=False))
    for source in (existing_case_files, reference_files):
        for path, content in source.items():
            normalized = Path(path).as_posix()
            if normalized in FLOW_MODEL_PATH_MARKERS:
                return True
            if normalized in {"system/fvSchemes", "system/fvSolution", "constant/thermophysicalProperties"}:
                evidence_parts.append(normalized)
                evidence_parts.append(_truncate(content, 1200))
    return _text_has_any_token(" ".join(evidence_parts), FLOW_MODEL_EVIDENCE_TERMS)


def _text_has_any_token(text: str, tokens: set[str]) -> bool:
    compact = text.lower().replace("_", "").replace(" ", "")
    lowered = text.lower()
    return any(token in lowered or token.replace("-", "") in compact for token in tokens)


def _validate_plan(
    raw: dict[str, Any],
    *,
    intent: Any | None = None,
    existing_fields: set[str],
    existing_case_files: dict[str, str],
    reference_files: dict[str, str] | None = None,
    reference_derived: bool | None = None,
    available_setup_skill_ids: set[str] | None = None,
    available_deterministic_setup_skill_ids: set[str] | None = None,
    allow_mesh_sort: bool = False,
    allow_postprocessing: bool = True,
) -> SetupAgentPlan:
    actions = []
    warnings = [str(item) for item in raw.get("warnings", [])]
    for index, item in enumerate(raw.get("actions", [])):
        tool_name = item.get("tool_name")
        if tool_name not in ALLOWED_SETUP_TOOLS:
            raise ValueError(f"setup plan used disallowed MCP tool: {tool_name}")
        if not allow_postprocessing and tool_name in POSTPROCESS_SETUP_TOOLS:
            warnings.append(f"Skipped {tool_name} because postprocessing is disabled for this run.")
            continue
        arguments = item.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError(f"setup plan action arguments must be an object: {tool_name}")
        arguments = _normalize_setup_tool_arguments(str(tool_name), arguments)
        if tool_name == "create_field_file":
            arguments = _normalize_created_field_from_intent(arguments, intent, warnings)
            field_name = str(arguments.get("field_name", ""))
            if field_name in existing_fields and not arguments.get("overwrite"):
                warnings.append(
                    f"Skipped create_field_file for existing field 0/{field_name}; use patch tools or inherited reference values."
                )
                continue
            if isinstance(arguments.get("boundary_field"), dict):
                arguments["boundary_field"] = _normalize_boundary_field(arguments["boundary_field"])
        if tool_name == "write_openfoam_file":
            relative_path = Path(str(arguments.get("relative_path", ""))).as_posix()
            if _is_protected_existing_setup_write(relative_path, existing_case_files) and not _has_prior_static_validation(raw.get("actions", []), index):
                warnings.append(
                    f"Skipped whole-file rewrite for existing {relative_path}; use patch tools for entry/block updates."
                )
                continue
        if tool_name == "sort_poly_mesh_boundary_by_start_face" and not allow_mesh_sort:
            warnings.append(
                "Skipped sort_poly_mesh_boundary_by_start_face because current setup evidence did not include "
                "mesh_boundary_startface_order."
            )
            continue
        if tool_name == "patch_boundary_field" and isinstance(arguments.get("patch_body"), dict):
            arguments["patch_body"] = _patch_body_from_dict(arguments["patch_body"])
        actions.append(
            MCPAction(
                action_id=f"llm-setup:{index}:{tool_name}",
                tool_name=tool_name,
                arguments=arguments,
            )
        )
    if not actions or actions[-1].tool_name != "validate_case_static":
        actions.append(
            MCPAction(
                action_id=f"llm-setup:{len(actions)}:validate_case_static",
                tool_name="validate_case_static",
                arguments={"case_path": "${case_path}"},
            )
        )
    use_reference_guards = bool(reference_files) if reference_derived is None else bool(reference_files and reference_derived)
    if use_reference_guards:
        actions, guard_warnings = _ensure_initial_generation_actions(
            actions,
            existing_case_files=existing_case_files,
            reference_files=reference_files,
            intent=intent,
        )
        warnings.extend(guard_warnings)
        actions, scope_warnings = _apply_intent_edit_scope(
            actions,
            intent=intent,
            existing_case_files=existing_case_files,
        )
        warnings.extend(scope_warnings)
        actions, mesh_warnings = _ensure_mesh_inspection_before_mutations(
            actions,
            existing_case_files=existing_case_files,
        )
        warnings.extend(mesh_warnings)
    actions = _ensure_file_content_validation_before_writes(actions)
    actions = _ensure_perfect_gas_energy_reconcile_before_final_validation(
        actions,
        existing_case_files=existing_case_files,
    )
    actions = _ensure_fvsolution_solver_normalize_before_final_validation(
        actions,
        existing_case_files=existing_case_files,
    )
    deterministic_setup_skill_available = (
        DETERMINISTIC_SETUP_GUARD_SKILL_ID in (available_deterministic_setup_skill_ids or set())
    )
    if not deterministic_setup_skill_available:
        actions, skipped_guard_tools = _filter_unskilled_deterministic_setup_guard_actions(actions)
        if "write_openfoam_file" in skipped_guard_tools:
            warnings = [
                item
                for item in warnings
                if not item.startswith("Inserted inherited reference write for missing initial file:")
            ]
        if "reconcile_boundary_fields" in skipped_guard_tools:
            warnings = [
                item
                for item in warnings
                if item != "Inserted boundary reconciliation before static validation."
            ]
        for tool_name in skipped_guard_tools:
            warnings.append(
                f"Skipped deterministic setup guard action {tool_name}; "
                f"{DETERMINISTIC_SETUP_GUARD_SKILL_ID} is not available."
            )
    adopted_setup_skill_ids = _adopted_setup_skill_ids(raw, available_setup_skill_ids or set())
    for skill_id in _deterministic_setup_skill_adoptions(
        actions,
        available_deterministic_setup_skill_ids or set(),
    ):
        if skill_id not in adopted_setup_skill_ids:
            adopted_setup_skill_ids.append(skill_id)
    return SetupAgentPlan(
        diagnosis=str(raw.get("diagnosis", "LLM setup plan")),
        actions=actions,
        adopted_setup_skill_ids=adopted_setup_skill_ids,
        assumptions_used=[str(item) for item in raw.get("assumptions_used", [])],
        warnings=warnings,
    )


def _result_has_diagnostic_type(result: Any, diagnostic_type: str) -> bool:
    payloads = []
    diagnostics = getattr(result, "diagnostics", None)
    if diagnostics:
        payloads.extend(diagnostics)
    artifacts = getattr(result, "artifacts", None)
    if isinstance(artifacts, dict):
        payloads.extend(artifacts.get("findings") or [])
    for item in payloads:
        if isinstance(item, dict) and item.get("type") == diagnostic_type:
            return True
    return False


def _normalize_setup_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    allowed = SETUP_TOOL_ARGUMENT_NAMES.get(tool_name)
    if not allowed:
        return dict(arguments)
    return {key: value for key, value in arguments.items() if key in allowed}


def _is_protected_existing_setup_write(relative_path: str, existing_case_files: dict[str, str]) -> bool:
    normalized = Path(relative_path).as_posix()
    if normalized in PROTECTED_EXISTING_SETUP_WRITE_PATHS and normalized in existing_case_files:
        return True
    if normalized.startswith("0/") and normalized in existing_case_files:
        return True
    return False


def _has_prior_static_validation(raw_actions: Any, current_index: int) -> bool:
    if not isinstance(raw_actions, list):
        return False
    for item in raw_actions[:current_index]:
        if isinstance(item, dict) and item.get("tool_name") == "validate_case_static":
            return True
    return False


def _ensure_perfect_gas_energy_reconcile_before_final_validation(
    actions: list[MCPAction],
    *,
    existing_case_files: dict[str, str],
) -> list[MCPAction]:
    if any(action.tool_name == "reconcile_perfect_gas_energy_temperature" for action in actions):
        return actions
    touched_paths = _setup_action_touched_paths(actions)
    available_paths = {Path(path).as_posix() for path in existing_case_files} | touched_paths
    if not {
        "0/T",
        "0/e",
        "constant/thermophysicalProperties",
    }.issubset(available_paths):
        return actions
    reconcile = MCPAction(
        action_id="llm-setup:auto:reconcile_perfect_gas_energy_temperature",
        tool_name="reconcile_perfect_gas_energy_temperature",
        arguments={"case_path": "${case_path}"},
    )
    validation_index = _final_static_validation_index(actions)
    return actions[:validation_index] + [reconcile] + actions[validation_index:]


def _ensure_fvsolution_solver_normalize_before_final_validation(
    actions: list[MCPAction],
    *,
    existing_case_files: dict[str, str],
) -> list[MCPAction]:
    if any(action.tool_name == "normalize_fvsolution_solver_blocks" for action in actions):
        return actions
    touched_paths = _setup_action_touched_paths(actions)
    available_paths = {Path(path).as_posix() for path in existing_case_files} | touched_paths
    if "system/fvSolution" not in available_paths:
        return actions
    if not any(path.startswith("0/") or path == "system/fvSolution" for path in touched_paths):
        return actions
    normalize = MCPAction(
        action_id="llm-setup:auto:normalize_fvsolution_solver_blocks",
        tool_name="normalize_fvsolution_solver_blocks",
        arguments={"case_path": "${case_path}"},
    )
    validation_index = _final_static_validation_index(actions)
    return actions[:validation_index] + [normalize] + actions[validation_index:]


def _final_static_validation_index(actions: list[MCPAction]) -> int:
    return next(
        (index for index in range(len(actions) - 1, -1, -1) if actions[index].tool_name == "validate_case_static"),
        len(actions),
    )


def _setup_action_touched_paths(actions: list[MCPAction]) -> set[str]:
    paths: set[str] = set()
    for action in actions:
        arguments = action.arguments
        if action.tool_name == "create_field_file" and arguments.get("field_name"):
            location = str(arguments.get("location", "0")).strip("/") or "0"
            paths.add(f"{location}/{arguments['field_name']}")
        for key in ("relative_path", "field_relative_path", "target_relative_path"):
            value = arguments.get(key)
            if value:
                paths.add(Path(str(value)).as_posix())
    return paths


def _adopted_setup_skill_ids(raw: dict[str, Any], available_setup_skill_ids: set[str]) -> list[str]:
    raw_ids = raw.get("adopted_setup_skill_ids", raw.get("used_setup_skill_ids", []))
    if not isinstance(raw_ids, list):
        return []
    adopted: list[str] = []
    for item in raw_ids:
        skill_id = str(item)
        if skill_id in available_setup_skill_ids and skill_id not in adopted:
            adopted.append(skill_id)
    return adopted


def _deterministic_setup_skill_adoptions(
    actions: list[MCPAction],
    available_skill_ids: set[str],
) -> list[str]:
    if DETERMINISTIC_SETUP_GUARD_SKILL_ID not in available_skill_ids:
        return []
    for action in actions:
        if action.action_id.startswith(("llm-setup:auto:", "llm-setup:guard:")):
            return [DETERMINISTIC_SETUP_GUARD_SKILL_ID]
    return []


def _filter_unskilled_deterministic_setup_guard_actions(
    actions: list[MCPAction],
) -> tuple[list[MCPAction], list[str]]:
    filtered: list[MCPAction] = []
    skipped: list[str] = []
    for action in actions:
        if (
            action.action_id.startswith(("llm-setup:auto:", "llm-setup:guard:"))
            and action.tool_name in DETERMINISTIC_SETUP_GUARD_MUTATING_TOOLS
        ):
            skipped.append(action.tool_name)
            continue
        filtered.append(action)
    return filtered, skipped


def _ensure_boundary_reconcile_before_validation(
    actions: list[MCPAction],
) -> tuple[list[MCPAction], list[str]]:
    validation_index = next(
        (index for index, action in enumerate(actions) if action.tool_name == "validate_case_static"),
        len(actions),
    )
    before_validation = actions[:validation_index]
    if any(action.tool_name == "reconcile_boundary_fields" for action in before_validation):
        return actions, []
    reconcile = MCPAction(
        action_id="llm-setup:guard:reconcile_boundary_fields",
        tool_name="reconcile_boundary_fields",
        arguments={"case_path": "${case_path}", "apply_missing": True},
    )
    return (
        actions[:validation_index] + [reconcile] + actions[validation_index:],
        ["Inserted boundary reconciliation before static validation."],
    )


def _ensure_mesh_inspection_before_mutations(
    actions: list[MCPAction],
    *,
    existing_case_files: dict[str, str],
) -> tuple[list[MCPAction], list[str]]:
    if not existing_case_files:
        return actions, []
    mutation_tools = {
        "create_field_file",
        "patch_boundary_field",
        "patch_dictionary_block",
        "patch_dictionary_entry",
        "remove_dictionary_block",
        "normalize_boundary_field_nested_patch_bodies",
        "sort_poly_mesh_boundary_by_start_face",
        "write_openfoam_file",
    }
    first_mutation = next(
        (index for index, action in enumerate(actions) if action.tool_name in mutation_tools),
        None,
    )
    if first_mutation is None:
        return actions, []
    before = actions[:first_mutation]
    inserted: list[MCPAction] = []
    warnings: list[str] = []
    if not any(action.tool_name == "inspect_case" for action in before):
        inserted.append(
            MCPAction(
                action_id="llm-setup:guard:inspect_case_before_mutation",
                tool_name="inspect_case",
                arguments={"case_path": "${case_path}"},
            )
        )
        warnings.append("Inserted inspect_case before setup mutations.")
    if not any(action.tool_name == "inspect_mesh_boundary" for action in before):
        inserted.append(
            MCPAction(
                action_id="llm-setup:guard:inspect_mesh_boundary_before_mutation",
                tool_name="inspect_mesh_boundary",
                arguments={"case_path": "${case_path}"},
            )
        )
        warnings.append("Inserted inspect_mesh_boundary before setup mutations.")
    if not any(action.tool_name == "infer_patch_roles" for action in before):
        inserted.append(
            MCPAction(
                action_id="llm-setup:guard:infer_patch_roles_before_mutation",
                tool_name="infer_patch_roles",
                arguments={"case_path": "${case_path}"},
            )
        )
        warnings.append("Inserted infer_patch_roles before setup mutations.")
    if not inserted:
        return actions, []
    return actions[:first_mutation] + inserted + actions[first_mutation:], warnings


def _apply_intent_edit_scope(
    actions: list[MCPAction],
    *,
    intent: Any | None,
    existing_case_files: dict[str, str],
) -> tuple[list[MCPAction], list[str]]:
    if not existing_case_files:
        return actions, []
    scope = _setup_edit_scope(intent)
    suppressed_write_signatures = {
        (
            Path(str(action.arguments.get("relative_path", ""))).as_posix(),
            str(action.arguments.get("content") or ""),
        )
        for action in actions
        if action.tool_name == "write_openfoam_file"
        and _scope_gate_decision(action, existing_case_files=existing_case_files, scope=scope)
    }
    filtered: list[MCPAction] = []
    removed: list[str] = []
    for action in actions:
        if action.tool_name == "validate_openfoam_file_content":
            signature = (
                Path(str(action.arguments.get("relative_path", ""))).as_posix(),
                str(action.arguments.get("content") or ""),
            )
            if signature in suppressed_write_signatures:
                removed.append(f"validate_openfoam_file_content {signature[0]} paired with suppressed rewrite")
                continue
        decision = _scope_gate_decision(action, existing_case_files=existing_case_files, scope=scope)
        if decision:
            removed.append(decision)
            continue
        filtered.append(action)
    if not removed:
        return actions, []
    by_reason: dict[str, int] = {}
    for item in removed:
        by_reason[item] = by_reason.get(item, 0) + 1
    warnings = [
        "Intent edit scope suppressed setup edits outside explicit user/mesh authorization: "
        + ", ".join(f"{count}x {reason}" for reason, count in sorted(by_reason.items()))
    ]
    return filtered, warnings


def _setup_edit_scope(intent: Any | None) -> dict[str, Any]:
    entries: set[str] = {"system/controlDict:application"}
    entry_values: dict[str, set[str]] = {}
    blocks: set[str] = set()
    boundary_fields: set[str] = set()
    def allow_entry(target: str, value: Any = None) -> None:
        entries.add(target)
        if value is not None:
            entry_values.setdefault(target, set()).add(_normalize_scope_value(value))

    if intent is None:
        return {"entries": entries, "entry_values": entry_values, "blocks": blocks, "boundary_fields": boundary_fields}
    profile = getattr(intent, "edit_profile", None)
    if not isinstance(profile, dict):
        profile = {}
    runtime_controls = getattr(intent, "runtime_controls", None)
    if isinstance(runtime_controls, dict):
        for key, value in runtime_controls.items():
            if value is not None:
                allow_entry(f"system/controlDict:{key}", value)
    for requirement in getattr(intent, "boundary_requirements", []) or []:
        if isinstance(requirement, dict) and requirement.get("patch"):
            boundary_fields.add(str(requirement["patch"]).lower())
    for item in profile.get("explicit_parameters", []) or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        name = str(item.get("name") or "").strip()
        if not kind or not name:
            continue
        lower_name = name.lower()
        if kind == "solver":
            allow_entry("system/controlDict:application", item.get("value"))
        elif kind == "runtime":
            allow_entry(f"system/controlDict:{name}", item.get("value"))
        elif kind == "gravity":
            allow_entry("constant/g:value", item.get("value"))
            allow_entry("constant/g:dimensions")
        elif kind == "mrf":
            blocks.add("system/fvOptions:MRFSource")
            allow_entry("constant/dynamicMeshDict:amplitude")
            allow_entry("constant/dynamicMeshDict:omega")
            allow_entry("constant/dynamicMeshDict:cellZone")
            allow_entry("constant/dynamicMeshDict:motionSolver")
        elif kind == "turbulence":
            allow_entry(f"constant/turbulenceProperties:{name}", item.get("value"))
            if lower_name in {"model", "rasmodel", "cg"}:
                blocks.add("constant/turbulenceProperties:RAS")
        elif kind in {"rheology", "phase"}:
            if lower_name in {"transportmodel", "rho", "nu", "binghamcoeff", "binghamexponent", "binghamoffset", "mumax"}:
                allow_entry(f"constant/transportProperties:{name}", item.get("value"))
            if kind == "phase" and lower_name.startswith("initial_"):
                field_name = name[len("initial_") :]
                allow_entry(f"0/{field_name}:internalField", item.get("value"))
        elif kind == "boundary":
            boundary_fields.add(lower_name)
    return {"entries": entries, "entry_values": entry_values, "blocks": blocks, "boundary_fields": boundary_fields}


def _json_setup_edit_scope(scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "setup_edit_scope.v1",
        "allowed_entries": sorted(str(item) for item in scope.get("entries", set())),
        "allowed_entry_values": {
            str(key): sorted(str(item) for item in values)
            for key, values in (scope.get("entry_values") or {}).items()
        },
        "allowed_blocks": sorted(str(item) for item in scope.get("blocks", set())),
        "allowed_boundary_patches": sorted(str(item) for item in scope.get("boundary_fields", set())),
        "policy": (
            "For reference-derived existing high-risk files, setup may use these targets for user-intent edits. "
            "Small dictionary repairs outside this list require current mesh/static-validation evidence and final validation."
        ),
    }


def _scope_gate_decision(
    action: MCPAction,
    *,
    existing_case_files: dict[str, str],
    scope: dict[str, set[str]],
) -> str | None:
    tool = action.tool_name
    rel = Path(str(action.arguments.get("relative_path", ""))).as_posix()
    if tool == "patch_boundary_field":
        field_rel = Path(str(action.arguments.get("field_relative_path", ""))).as_posix()
        patch = str(action.arguments.get("patch_name") or "").lower()
        if field_rel in existing_case_files and field_rel.startswith("0/") and patch not in scope["boundary_fields"]:
            return f"boundary patch {field_rel}:{patch or '<missing>'}"
        return None
    if not rel:
        return None
    if tool == "write_openfoam_file":
        if rel in existing_case_files and rel in REFERENCE_DERIVED_SCOPE_GATED_PATHS:
            return f"whole-file rewrite {rel}"
        return None
    if tool == "validate_openfoam_file_content":
        if rel in existing_case_files and rel in REFERENCE_DERIVED_SCOPE_GATED_PATHS:
            return f"full-content validation {rel}"
        return None
    if tool == "remove_dictionary_block":
        return None
    if tool == "patch_dictionary_entry":
        if rel not in existing_case_files or rel not in REFERENCE_DERIVED_SCOPE_GATED_PATHS:
            return None
        key = str(action.arguments.get("key") or "")
        candidates = _entry_scope_candidates(rel, key)
        if not candidates & scope["entries"]:
            return f"entry patch {rel}:{key or '<missing>'}"
        if not _scope_value_allowed(candidates, action.arguments.get("value"), scope):
            return f"entry value {rel}:{key or '<missing>'}"
        return None
    if tool == "patch_dictionary_block":
        if rel not in existing_case_files or rel not in REFERENCE_DERIVED_SCOPE_GATED_PATHS:
            return None
        block_name = str(action.arguments.get("block_name") or "")
        candidates = _block_scope_candidates(rel, block_name)
        if not candidates & scope["blocks"]:
            return f"block patch {rel}:{block_name or '<missing>'}"
        return None
    return None


def _entry_scope_candidates(relative_path: str, key: str) -> set[str]:
    parts = [part for part in str(key).replace("\\", "/").split("/") if part]
    names = {key}
    if parts:
        names.add(parts[-1])
        if len(parts) >= 2:
            names.add("/".join(parts[-2:]))
    return {f"{relative_path}:{name}" for name in names}


def _block_scope_candidates(relative_path: str, block_name: str) -> set[str]:
    parts = [part for part in str(block_name).replace("\\", "/").split("/") if part]
    names = {block_name}
    if parts:
        names.add(parts[-1])
        if len(parts) >= 2:
            names.add("/".join(parts[-2:]))
    return {f"{relative_path}:{name}" for name in names}


def _scope_value_allowed(candidates: set[str], value: Any, scope: dict[str, Any]) -> bool:
    entry_values = scope.get("entry_values")
    if not isinstance(entry_values, dict):
        return True
    allowed_values: set[str] = set()
    for candidate in candidates:
        values = entry_values.get(candidate)
        if values:
            allowed_values.update(str(item) for item in values)
    if not allowed_values:
        return True
    actual = _normalize_scope_value(value)
    return any(item and item in actual for item in allowed_values)


def _normalize_scope_value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(_normalize_scope_value(item) for item in value)
    return str(value).strip().strip(";").replace("uniform", "").replace("(", " ").replace(")", " ").lower()


def _ensure_initial_generation_actions(
    actions: list[MCPAction],
    *,
    existing_case_files: dict[str, str],
    reference_files: dict[str, str],
    intent: Any | None = None,
) -> tuple[list[MCPAction], list[str]]:
    planned_paths = _planned_written_paths(actions)
    existing_paths = set(existing_case_files)
    missing_reference_paths = [
        rel
        for rel in _initial_reference_paths(reference_files)
        if rel not in existing_paths and rel not in planned_paths
        and _reference_path_allowed_for_initial_inheritance(rel, intent=intent)
    ]
    if not missing_reference_paths:
        return actions, []

    guard_actions = [
        MCPAction(
            action_id=f"llm-setup:guard:{index}:write_openfoam_file",
            tool_name="write_openfoam_file",
            arguments={
                "case_path": "${case_path}",
                "relative_path": rel,
                "content": reference_files[rel],
            },
        )
        for index, rel in enumerate(missing_reference_paths)
    ]
    warnings = [
        f"Inserted inherited reference write for missing initial file: {rel}"
        for rel in missing_reference_paths
    ]

    validation_index = next(
        (index for index, action in enumerate(actions) if action.tool_name == "validate_case_static"),
        len(actions),
    )
    return actions[:validation_index] + guard_actions + actions[validation_index:], warnings


def _reference_path_allowed_for_initial_inheritance(relative_path: str, *, intent: Any | None) -> bool:
    rel = Path(relative_path).as_posix()
    if rel in {"system/controlDict", "system/fvSchemes", "system/fvSolution"}:
        return True
    intent_text = _intent_search_text(intent)
    solver = str(getattr(intent, "solver_hint", "") or "").lower()
    if rel == "constant/dynamicMeshDict":
        return any(token in intent_text for token in ("dynamic mesh", "moving mesh", "oscillat", "motion", "mrf"))
    if rel == "constant/waveProperties":
        return any(token in intent_text for token in ("wave", "wavemaker", "solitary", "paddle"))
    if rel == "constant/phaseProperties":
        return (
            any(token in intent_text for token in ("multiphase", "two phase", "two-phase", "phase", "bubble", "interfoam"))
            or "interfoam" in solver
            or "twophase" in solver
        )
    if rel == "constant/thermophysicalProperties":
        return any(token in intent_text for token in ("compressible", "thermal", "temperature", "heat", "rho", "sonic")) or any(
            token in solver for token in ("rho", "sonic", "buoyant", "reacting")
        )
    if rel == "constant/turbulenceProperties":
        return any(token in intent_text for token in ("turbulence", "ras", "les", "laminar", "rans"))
    if rel == "constant/transportProperties":
        return any(token in intent_text for token in ("viscos", "nu ", "transport", "laminar", "newtonian", "non-newtonian"))
    if rel == "constant/g":
        return any(token in intent_text for token in ("gravity", "buoyancy", "buoyant", "free surface", "wave"))
    if rel == "system/fvOptions":
        return any(token in intent_text for token in ("fvoptions", "source term", "porous", "porosity", "mrf", "actuator"))
    if rel.startswith("0/"):
        return rel[2:].lower() in _intent_explicit_initial_fields(intent)
    return False


def _intent_search_text(intent: Any | None) -> str:
    if intent is None:
        return ""
    parts = [
        str(getattr(intent, "case_id", "") or ""),
        str(getattr(intent, "description", "") or ""),
        str(getattr(intent, "solver_hint", "") or ""),
        " ".join(str(item) for item in getattr(intent, "physics_tags", []) or []),
    ]
    return " ".join(parts).lower()


def _intent_explicit_initial_fields(intent: Any | None) -> set[str]:
    if intent is None:
        return set()
    profile = getattr(intent, "edit_profile", None)
    if not isinstance(profile, dict):
        return set()
    fields: set[str] = set()
    for item in profile.get("explicit_parameters", []) or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        kind = str(item.get("kind") or "").lower()
        lower = name.lower()
        if kind == "phase" and lower.startswith("initial_"):
            fields.add(lower[len("initial_") :])
        elif lower.startswith("initial_"):
            fields.add(lower[len("initial_") :])
        elif lower.endswith("_initial"):
            fields.add(lower[: -len("_initial")])
    return fields


def _ensure_file_content_validation_before_writes(actions: list[MCPAction]) -> list[MCPAction]:
    validated: list[MCPAction] = []
    for action in actions:
        if (
            action.tool_name == "write_openfoam_file"
            and not action.action_id.startswith("llm-setup:guard:")
            and action.arguments.get("relative_path")
            and isinstance(action.arguments.get("content"), str)
            and not _previous_action_validates_content(validated, action)
        ):
            validated.append(
                MCPAction(
                    action_id=f"{action.action_id}:preflight:validate_openfoam_file_content",
                    tool_name="validate_openfoam_file_content",
                    arguments={
                        "case_path": action.arguments.get("case_path", "${case_path}"),
                        "relative_path": action.arguments["relative_path"],
                        "content": action.arguments["content"],
                    },
                )
            )
        validated.append(action)
    return validated


def _previous_action_validates_content(actions: list[MCPAction], write_action: MCPAction) -> bool:
    if not actions:
        return False
    previous = actions[-1]
    return (
        previous.tool_name == "validate_openfoam_file_content"
        and previous.arguments.get("relative_path") == write_action.arguments.get("relative_path")
        and previous.arguments.get("content") == write_action.arguments.get("content")
    )


def _planned_written_paths(actions: list[MCPAction]) -> set[str]:
    paths: set[str] = set()
    for action in actions:
        arguments = action.arguments
        if action.tool_name == "write_openfoam_file" and arguments.get("relative_path"):
            paths.add(Path(str(arguments["relative_path"])).as_posix())
        if action.tool_name == "create_field_file" and arguments.get("field_name"):
            location = str(arguments.get("location", "0")).strip("/") or "0"
            paths.add(f"{location}/{arguments['field_name']}")
    return paths


def _initial_reference_paths(reference_files: dict[str, str]) -> list[str]:
    priority = [
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "system/fvOptions",
        "constant/g",
        "constant/dynamicMeshDict",
        "constant/waveProperties",
        "constant/transportProperties",
        "constant/turbulenceProperties",
        "constant/thermophysicalProperties",
        "constant/phaseProperties",
    ]
    selected = [rel for rel in priority if rel in reference_files]
    selected.extend(sorted(rel for rel in reference_files if rel.startswith("0/")))
    return selected


def _normalize_boundary_field(boundary_field: dict[str, Any]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for patch, body in boundary_field.items():
        if isinstance(body, str):
            normalized[patch] = body
        elif isinstance(body, dict):
            lines = []
            for key, value in body.items():
                if value is None:
                    continue
                lines.append(f"{key} {value};")
            normalized[patch] = "\n".join(lines)
        else:
            normalized[patch] = str(body)
    return normalized


def _normalize_created_field_from_intent(
    arguments: dict[str, Any],
    intent: Any | None,
    warnings: list[str],
) -> dict[str, Any]:
    field_name = _canonical_initial_field_name(str(arguments.get("field_name") or ""))
    if not field_name:
        return arguments
    initial_fields = _intent_explicit_initial_field_values(intent)
    explicit_value = initial_fields.get(field_name.lower())
    if not explicit_value:
        return arguments
    normalized = dict(arguments)
    if normalized.get("internal_field") != explicit_value:
        normalized["internal_field"] = explicit_value
        warnings.append(
            f"Adjusted create_field_file for 0/{field_name} to use explicit intent internalField {explicit_value}."
        )
    return normalized


def _intent_explicit_initial_field_values(intent: Any | None) -> dict[str, str]:
    if intent is None:
        return {}
    profile = getattr(intent, "edit_profile", None)
    if not isinstance(profile, dict):
        return {}
    values: dict[str, str] = {}
    for item in profile.get("explicit_parameters", []) or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").lower() != "initial_field":
            continue
        name = _canonical_initial_field_name(str(item.get("name") or ""))
        value = str(item.get("value") or "").strip()
        if name and value.startswith("uniform "):
            values[name.lower()] = value
    return values


def _canonical_initial_field_name(name: str) -> str:
    lower = name.strip().lower()
    return {
        "u": "U",
        "velocity": "U",
        "p": "p",
        "pressure": "p",
        "t": "T",
        "temperature": "T",
        "nutilda": "nuTilda",
        "nu_tilda": "nuTilda",
    }.get(lower, name.strip())


def _patch_body_from_dict(body: dict[str, Any]) -> str:
    lines = []
    for key, value in body.items():
        if value is None:
            continue
        lines.append(f"{key} {value};")
    return "\n".join(lines)


def _available_setup_tools(*, allow_postprocessing: bool = True) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": _truncate(str(schema.get("description", "")), 240),
            "required": schema.get("required", []),
        }
        for name, schema in sorted(OPENFOAM_MCP_TOOLS.items())
        if name in ALLOWED_SETUP_TOOLS
        and (allow_postprocessing or name not in POSTPROCESS_SETUP_TOOLS)
    ]


def _setup_planning_payload(
    context: SetupContext,
    reference_root: Path,
    *,
    existing_case_files: dict[str, str],
    profile: str,
) -> dict[str, Any]:
    if profile == "ultra_compact":
        reference_limit = 320
        skill_limit = 3
        skill_md_chars = 480
        assumptions = _assumption_snapshots(context.assumptions, value_chars=120, limit=36)
        reference_snapshots = _reference_file_snapshots(reference_root, max_chars=reference_limit)
        existing_snapshots = _file_head_snapshots(existing_case_files, max_chars=260)
        tools = [
            item
                for item in _available_setup_tools(allow_postprocessing=context.postprocessing_enabled)
            if item["name"]
            in {
                "inspect_case",
                "infer_patch_roles",
                "inspect_control_dict_functions",
                "reconcile_boundary_fields",
                "patch_dictionary_block",
                "normalize_boundary_field_nested_patch_bodies",
                "patch_boundary_field",
                "write_openfoam_file",
                "validate_openfoam_file_content",
                "validate_case_static",
            }
        ]
    else:
        reference_limit = 700
        skill_limit = 4
        skill_md_chars = 900
        assumptions = _assumption_snapshots(context.assumptions, value_chars=180, limit=48)
        reference_snapshots = _reference_file_snapshots(reference_root, max_chars=reference_limit)
        existing_snapshots = existing_case_files
        tools = _available_setup_tools(allow_postprocessing=context.postprocessing_enabled)
    payload = {
        "payload_profile": {
            "name": profile,
            "reference_snapshot_max_chars": reference_limit,
            "existing_case_file_count": len(existing_snapshots),
            "reference_file_count": len(reference_snapshots),
            "setup_skill_count": min(len(context.setup_skills), skill_limit),
            "base_guideline_count": len(context.base_guidelines),
            "assumption_count": len(assumptions),
            "postprocessing_enabled": context.postprocessing_enabled,
        },
        "postprocessing_enabled": context.postprocessing_enabled,
        "setup_strategy": _setup_strategy(context, existing_snapshots),
        "setup_edit_scope": _json_setup_edit_scope(_setup_edit_scope(context.intent)),
        "case_path_placeholder": "${case_path}",
        "intent": context.intent.model_dump(mode="json") if context.intent else None,
        "selected_reference": context.reference.model_dump(mode="json") if context.reference else None,
        "assumptions": assumptions,
        "retrieved_setup_skills": _setup_skill_snapshots(
            context.setup_skills,
            limit=skill_limit,
            skill_md_chars=skill_md_chars,
        ),
        "base_guideline_protocols": _setup_base_guideline_protocols(context.base_guidelines),
        "base_guideline_catalog": _setup_base_guideline_catalog(context.base_guidelines),
        "reference_file_snapshots": reference_snapshots,
        "existing_case_file_snapshots": existing_snapshots,
        "available_tools": tools,
    }
    flow_model_decision = _flow_model_decision_requirement(
        context,
        existing_case_files=existing_case_files,
        reference_files=reference_snapshots,
    )
    if flow_model_decision:
        payload["flow_model_decision_required"] = flow_model_decision
    if _program_coupling_evidence_enabled():
        coupling: dict[str, Any] = {}
        reference_coupling = _program_coupling_summary(reference_root)
        existing_coupling = _program_coupling_summary(context.case_path)
        if reference_coupling:
            coupling["reference"] = reference_coupling
        if existing_coupling:
            coupling["existing"] = existing_coupling
        if coupling:
            payload["program_coupling_evidence"] = coupling
    return payload


def _flow_model_decision_requirement(
    context: SetupContext,
    *,
    existing_case_files: dict[str, str],
    reference_files: dict[str, str],
) -> dict[str, Any] | None:
    if not _has_flow_model_selection_skill(context):
        return None
    if not _has_flow_model_evidence(context, existing_case_files, reference_files):
        return None
    return {
        "required": True,
        "skill_id": FLOW_MODEL_SELECTION_SKILL_ID,
        "decision_to_record": (
            "Choose and record the simulationType/model family before modifying turbulenceProperties or "
            "model-specific initial fields."
        ),
        "do_not_hardcode": (
            "Do not choose kOmegaSST, kEpsilon, or laminar by fixed global policy. Decide from the current "
            "case evidence and explain why."
        ),
        "evidence_to_consider": [
            "user intent and requested physics",
            "selected reference case files",
            "solver family and existing fvSchemes/fvSolution entries",
            "mesh patch roles and wall/farfield/inlet/outlet evidence",
            "retrieved setup skill guidance and validation requirements",
        ],
        "must_precede_paths": sorted(FLOW_MODEL_PATH_MARKERS),
        "acceptable_record_locations": ["diagnosis", "assumptions_used"],
    }


def _setup_strategy(context: SetupContext, existing_snapshots: dict[str, str]) -> dict[str, Any]:
    has_existing_core = any(
        rel in existing_snapshots
        for rel in (
            "system/controlDict",
            "system/fvSchemes",
            "system/fvSolution",
            "constant/transportProperties",
        )
    )
    has_existing_fields = any(rel.startswith("0/") for rel in existing_snapshots)
    reference_present = context.reference is not None or context.reference_source_path is not None
    mode = "reference_derived_minimal_edit" if reference_present and (has_existing_core or has_existing_fields) else "generate_missing_files"
    return {
        "mode": mode,
        "reference_present": reference_present,
        "has_existing_core_files": has_existing_core,
        "has_existing_initial_fields": has_existing_fields,
        "instruction": (
            "Use the working case as the baseline; inspect mesh and patch roles first, preserve runnable reference "
            "settings, fill missing files from reference, and patch only explicit deltas."
            if mode == "reference_derived_minimal_edit"
            else "Create missing required files from reference and requirement evidence, then validate."
        ),
    }


def _assumption_snapshots(
    assumptions: list[Any],
    *,
    value_chars: int,
    limit: int,
) -> list[dict[str, Any]]:
    snapshots = []
    for item in assumptions[:limit]:
        dumped = item.model_dump(mode="json")
        if "value" in dumped:
            dumped["value"] = _truncate(json.dumps(dumped["value"], ensure_ascii=False), value_chars)
        snapshots.append(dumped)
    return snapshots


def _setup_skill_snapshots(
    skills: list[dict[str, Any]],
    *,
    limit: int = 5,
    skill_md_chars: int = 900,
) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    for item in skills[:limit]:
        snapshot = dict(item)
        skill_md = snapshot.get("skill_md")
        if isinstance(skill_md, str):
            snapshot["skill_md"] = _truncate(skill_md, skill_md_chars)
        snapshots.append(snapshot)
    return snapshots


def _chat_setup_with_optional_base_guidelines(
    client: JsonChatClient,
    *,
    system_prompt: str,
    payload: dict[str, Any],
    base_guidelines: list[dict[str, Any]],
    temperature: float,
) -> dict[str, Any]:
    raw = _chat_json_with_total_deadline(
        client,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=temperature,
    )
    requested_ids = _requested_setup_base_guideline_ids(raw, base_guidelines)
    if not requested_ids:
        return raw
    selected = [
        item
        for item in base_guidelines
        if str(item.get("skill_id")) in requested_ids
    ]
    detail_payload = {
        **payload,
        "base_guideline_request": {
            "requested_ids": requested_ids,
            "request_reason": raw.get("request_reason") or raw.get("diagnosis"),
            "instruction": "Use these selected base guideline details only where current setup evidence supports them, then return the final setup plan JSON.",
        },
        "base_guidelines": _setup_skill_snapshots(
            selected,
            limit=len(selected),
            skill_md_chars=900,
        ),
    }
    return _chat_json_with_total_deadline(
        client,
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(detail_payload, ensure_ascii=False)},
        ],
        temperature=temperature,
    )


def _requested_setup_base_guideline_ids(raw: dict[str, Any], base_guidelines: list[dict[str, Any]]) -> list[str]:
    valid = {str(item.get("skill_id")) for item in base_guidelines}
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


def _setup_base_guideline_catalog(base_guidelines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if _base_guideline_mode() in {"off", "protocol_only"}:
        return []
    catalog: list[dict[str, Any]] = []
    for item in base_guidelines:
        catalog.append(
            {
                "skill_id": item.get("skill_id"),
                "skill_type": item.get("skill_type"),
                "intent": item.get("intent"),
                "matched_evidence": ["setup_stage_candidate"],
            }
        )
    return catalog


def _setup_base_guideline_protocols(base_guidelines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if _base_guideline_mode() == "off":
        return []
    protocols: list[dict[str, Any]] = []
    for item in base_guidelines:
        if item.get("skill_type") != "setup":
            continue
        policy = item.get("policy") if isinstance(item.get("policy"), dict) else {}
        risk = policy.get("risk") if isinstance(policy.get("risk"), dict) else {}
        if risk.get("can_modify_case") is True:
            continue
        protocols.append(
            {
                "skill_id": item.get("skill_id"),
                "intent": item.get("intent"),
                "checks": policy.get("apply_when") or item.get("preconditions") or [],
                "do_not": policy.get("avoid_when") or item.get("forbidden_actions") or [],
            }
        )
    return protocols


def _reference_file_snapshots(case_path: Path, *, max_chars: int | None) -> dict[str, str]:
    rel_paths = [
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "system/fvOptions",
        "constant/g",
        "constant/dynamicMeshDict",
        "constant/waveProperties",
        "constant/transportProperties",
        "constant/turbulenceProperties",
        "constant/thermophysicalProperties",
        "constant/phaseProperties",
    ]
    zero_dir = case_path / "0"
    if zero_dir.is_dir():
        rel_paths.extend(
            (path.relative_to(case_path).as_posix() for path in sorted(zero_dir.iterdir()) if path.is_file())
        )
        include_dir = zero_dir / "include"
        if include_dir.is_dir():
            rel_paths.extend(
                path.relative_to(case_path).as_posix()
                for path in sorted(include_dir.iterdir())
                if path.is_file()
            )

    snapshots: dict[str, str] = {}
    for rel in rel_paths:
        path = case_path / rel
        if not path.is_file():
            continue
        text = read_text(path)
        snapshots[rel] = text if max_chars is None else text[:max_chars]
    return snapshots


def _case_file_snapshots(
    case_path: Path,
    *,
    max_system_chars: int = 900,
    max_field_chars: int = 500,
) -> dict[str, str]:
    snapshots: dict[str, str] = {}
    for rel in (
        "system/controlDict",
        "system/fvSchemes",
        "system/fvSolution",
        "system/fvOptions",
        "constant/g",
        "constant/dynamicMeshDict",
        "constant/waveProperties",
        "constant/transportProperties",
        "constant/turbulenceProperties",
        "constant/thermophysicalProperties",
        "constant/phaseProperties",
    ):
        path = case_path / rel
        if path.is_file():
            snapshots[rel] = _truncate(read_text(path), max_system_chars)
    zero_dir = case_path / "0"
    if zero_dir.is_dir():
        for path in sorted(zero_dir.iterdir()):
            if path.is_file():
                snapshots[path.relative_to(case_path).as_posix()] = _truncate(read_text(path), max_field_chars)
        include_dir = zero_dir / "include"
        if include_dir.is_dir():
            for path in sorted(include_dir.iterdir()):
                if path.is_file():
                    snapshots[path.relative_to(case_path).as_posix()] = _truncate(read_text(path), max_field_chars)
    return snapshots


def _file_head_snapshots(snapshots: dict[str, str], *, max_chars: int) -> dict[str, str]:
    return {rel: _truncate(text, max_chars) for rel, text in snapshots.items()}


def _truncate(text: str, max_chars: int | None) -> str:
    if max_chars is None or len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n/* ... truncated for setup planning ... */"


def _looks_like_timeout(exc: Exception) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, TimeoutError):
            return True
        text = f"{type(current).__name__}: {current}".lower()
        if "timed out" in text or "timeout" in text or "deadline exceeded" in text or "read operation timed out" in text:
            return True
        current = current.__cause__ or current.__context__
    return False


def _chat_json_with_total_deadline(
    client: JsonChatClient,
    messages: list[dict[str, str]],
    *,
    temperature: float,
) -> dict[str, Any]:
    timeout_seconds = getattr(client, "timeout_seconds", None)
    if timeout_seconds is None:
        return client.chat_json(messages, temperature=temperature)
    try:
        timeout = max(1.0, float(timeout_seconds))
    except (TypeError, ValueError):
        return client.chat_json(messages, temperature=temperature)
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            result_queue.put(("result", client.chat_json(messages, temperature=temperature)))
        except Exception as exc:
            result_queue.put(("error", exc))

    thread = threading.Thread(target=worker, name="setup-llm-planner", daemon=True)
    thread.start()
    try:
        kind, value = result_queue.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError(f"setup LLM total deadline exceeded after {timeout:g}s") from exc
    if kind == "error":
        raise value
    return value
