from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from evocfd.contracts import MCPAction, MCPResult
from evocfd.traces import TraceStore

from .schemas import OPENFOAM_MCP_TOOLS
from .tools import (
    analyze_solver_log,
    apply_komega_sst_rans_template,
    assess_openfoam_convergence,
    clean_case_outputs,
    collect_postprocessing_outputs,
    compare_postprocessing_results,
    copy_field_file_from_reference,
    create_field_file,
    ensure_pressure_reference_cell,
    extract_openfoam_postprocessing_results,
    find_reference_field_file,
    infer_patch_roles,
    infer_tmr_postprocess_targets,
    inspect_boundary_condition_health,
    inspect_control_dict_functions,
    inspect_initial_fields,
    inspect_case,
    inspect_mesh_boundary,
    inspect_numerical_settings,
    inspect_openfoam_dict,
    list_mcp_tools,
    lock_solver_application,
    materialize_fvdom_radiation_intensity_field,
    materialize_openfoam_include_file,
    materialize_thermal_shell_initial_fields,
    normalize_acmi_turbulence_constraint_patches,
    normalize_alpha_contact_angle_boundary,
    normalize_boundary_field_nested_patch_bodies,
    normalize_boundary_patch_required_values,
    normalize_boundary_patch_type_shorthand,
    normalize_control_dict_duplicate_entries,
    normalize_cyclic_acmi_patch_order,
    normalize_compressible_alphat_wall_functions,
    normalize_const_transport_viscosity,
    normalize_fvsolution_relaxation_factors_alias,
    normalize_freestream_boundary_condition,
    normalize_invalid_freestream_patch_types,
    initialize_bounded_thermo_startup_fields,
    initialize_positive_thermo_internal_energy,
    normalize_nonwall_wall_function_patch_types,
    normalize_openfoam2406_porosity_fvoptions,
    normalize_rhosimplefoam_pressure_controls,
    normalize_setfields_perfect_gas_energy,
    normalize_thermo_psi_boundary_fields,
    normalize_turbulence_model_names,
    normalize_turbulence_positive_initial_fields,
    normalize_fvsolution_model_solver_fields,
    normalize_fvsolution_solver_blocks,
    normalize_turbulence_transport_numerics,
    stabilize_spalart_allmaras_nutilda_transport,
    patch_boundary_field,
    patch_dictionary_block,
    patch_dictionary_entry,
    prepare_solver_continuation_from_latest_time,
    remove_boundary_patch_block,
    remove_dictionary_block,
    remove_dictionary_include,
    remove_missing_zone_fvoptions,
    remove_orphan_initial_field_files,
    remove_stale_refinement_level_files,
    probe_openfoam_environment,
    read_openfoam_file,
    reconcile_field_dimensions,
    reconcile_case_field_dimensions,
    reconcile_boundary_fields,
    reconcile_perfect_gas_energy_temperature,
    raise_field_relaxation_factors,
    render_postprocessing_report,
    render_postprocessing_visualization,
    remove_control_dict_functions,
    remove_boundary_patch_entry,
    run_openfoam_solver,
    run_openfoam_utility,
    set_internal_field_from_boundary_value,
    set_field_relaxation_factors,
    set_laminar_turbulence_for_compressible_smoke,
    set_limit_temperature_startup_guard,
    set_limit_velocity_startup_guard,
    set_solver_smoke_controls,
    set_limited_nonorthogonal_schemes,
    set_pressure_solver_fallback,
    set_simple_numerical_stabilization,
    set_transport_solver_fallback,
    sort_poly_mesh_boundary_by_start_face,
    summarize_check_mesh_log,
    summarize_residual_instability,
    upsert_openfoam_postprocessing,
    validate_case_modification_legality,
    validate_case_static,
    validate_openfoam_file_content,
    validate_fill_scope,
    write_openfoam_file,
)


ToolCallable = Callable[..., MCPResult]


class MCPDispatcher:
    """Schema-checking local dispatcher for OpenFOAM-MCP tools."""

    def __init__(self, trace_store: TraceStore | None = None) -> None:
        self.trace_store = trace_store
        self._tools: dict[str, ToolCallable] = {
            "inspect_case": inspect_case,
            "assess_openfoam_convergence": assess_openfoam_convergence,
            "infer_tmr_postprocess_targets": infer_tmr_postprocess_targets,
            "upsert_openfoam_postprocessing": upsert_openfoam_postprocessing,
            "collect_postprocessing_outputs": collect_postprocessing_outputs,
            "extract_openfoam_postprocessing_results": extract_openfoam_postprocessing_results,
            "compare_postprocessing_results": compare_postprocessing_results,
            "render_postprocessing_report": render_postprocessing_report,
            "render_postprocessing_visualization": render_postprocessing_visualization,
            "apply_komega_sst_rans_template": apply_komega_sst_rans_template,
            "inspect_boundary_condition_health": inspect_boundary_condition_health,
            "inspect_control_dict_functions": inspect_control_dict_functions,
            "inspect_initial_fields": inspect_initial_fields,
            "list_mcp_tools": list_mcp_tools,
            "ensure_pressure_reference_cell": ensure_pressure_reference_cell,
            "lock_solver_application": lock_solver_application,
            "materialize_fvdom_radiation_intensity_field": materialize_fvdom_radiation_intensity_field,
            "materialize_openfoam_include_file": materialize_openfoam_include_file,
            "materialize_thermal_shell_initial_fields": materialize_thermal_shell_initial_fields,
            "normalize_acmi_turbulence_constraint_patches": normalize_acmi_turbulence_constraint_patches,
            "normalize_alpha_contact_angle_boundary": normalize_alpha_contact_angle_boundary,
            "normalize_boundary_field_nested_patch_bodies": normalize_boundary_field_nested_patch_bodies,
            "normalize_boundary_patch_required_values": normalize_boundary_patch_required_values,
            "normalize_boundary_patch_type_shorthand": normalize_boundary_patch_type_shorthand,
            "normalize_control_dict_duplicate_entries": normalize_control_dict_duplicate_entries,
            "normalize_cyclic_acmi_patch_order": normalize_cyclic_acmi_patch_order,
            "normalize_compressible_alphat_wall_functions": normalize_compressible_alphat_wall_functions,
            "normalize_const_transport_viscosity": normalize_const_transport_viscosity,
            "normalize_fvsolution_relaxation_factors_alias": normalize_fvsolution_relaxation_factors_alias,
            "normalize_freestream_boundary_condition": normalize_freestream_boundary_condition,
            "normalize_invalid_freestream_patch_types": normalize_invalid_freestream_patch_types,
            "initialize_bounded_thermo_startup_fields": initialize_bounded_thermo_startup_fields,
            "initialize_positive_thermo_internal_energy": initialize_positive_thermo_internal_energy,
            "normalize_nonwall_wall_function_patch_types": normalize_nonwall_wall_function_patch_types,
            "normalize_openfoam2406_porosity_fvoptions": normalize_openfoam2406_porosity_fvoptions,
            "normalize_rhosimplefoam_pressure_controls": normalize_rhosimplefoam_pressure_controls,
            "normalize_setfields_perfect_gas_energy": normalize_setfields_perfect_gas_energy,
            "normalize_thermo_psi_boundary_fields": normalize_thermo_psi_boundary_fields,
            "normalize_turbulence_model_names": normalize_turbulence_model_names,
            "normalize_turbulence_positive_initial_fields": normalize_turbulence_positive_initial_fields,
            "normalize_fvsolution_model_solver_fields": normalize_fvsolution_model_solver_fields,
            "normalize_fvsolution_solver_blocks": normalize_fvsolution_solver_blocks,
            "normalize_turbulence_transport_numerics": normalize_turbulence_transport_numerics,
            "stabilize_spalart_allmaras_nutilda_transport": stabilize_spalart_allmaras_nutilda_transport,
            "inspect_openfoam_dict": inspect_openfoam_dict,
            "inspect_numerical_settings": inspect_numerical_settings,
            "infer_patch_roles": infer_patch_roles,
            "reconcile_boundary_fields": reconcile_boundary_fields,
            "create_field_file": create_field_file,
            "find_reference_field_file": find_reference_field_file,
            "copy_field_file_from_reference": copy_field_file_from_reference,
            "clean_case_outputs": clean_case_outputs,
            "inspect_mesh_boundary": inspect_mesh_boundary,
            "read_openfoam_file": read_openfoam_file,
            "reconcile_field_dimensions": reconcile_field_dimensions,
            "reconcile_case_field_dimensions": reconcile_case_field_dimensions,
            "reconcile_perfect_gas_energy_temperature": reconcile_perfect_gas_energy_temperature,
            "write_openfoam_file": write_openfoam_file,
            "validate_openfoam_file_content": validate_openfoam_file_content,
            "validate_case_static": validate_case_static,
            "validate_case_modification_legality": validate_case_modification_legality,
            "validate_fill_scope": validate_fill_scope,
            "patch_dictionary_entry": patch_dictionary_entry,
            "patch_dictionary_block": patch_dictionary_block,
            "prepare_solver_continuation_from_latest_time": prepare_solver_continuation_from_latest_time,
            "patch_boundary_field": patch_boundary_field,
            "remove_boundary_patch_entry": remove_boundary_patch_entry,
            "remove_boundary_patch_block": remove_boundary_patch_block,
            "remove_control_dict_functions": remove_control_dict_functions,
            "remove_dictionary_block": remove_dictionary_block,
            "remove_dictionary_include": remove_dictionary_include,
            "remove_missing_zone_fvoptions": remove_missing_zone_fvoptions,
            "remove_orphan_initial_field_files": remove_orphan_initial_field_files,
            "remove_stale_refinement_level_files": remove_stale_refinement_level_files,
            "probe_openfoam_environment": probe_openfoam_environment,
            "raise_field_relaxation_factors": raise_field_relaxation_factors,
            "run_openfoam_solver": run_openfoam_solver,
            "run_openfoam_utility": run_openfoam_utility,
            "set_solver_smoke_controls": set_solver_smoke_controls,
            "set_internal_field_from_boundary_value": set_internal_field_from_boundary_value,
            "set_field_relaxation_factors": set_field_relaxation_factors,
            "set_laminar_turbulence_for_compressible_smoke": set_laminar_turbulence_for_compressible_smoke,
            "set_limit_temperature_startup_guard": set_limit_temperature_startup_guard,
            "set_limit_velocity_startup_guard": set_limit_velocity_startup_guard,
            "set_limited_nonorthogonal_schemes": set_limited_nonorthogonal_schemes,
            "set_pressure_solver_fallback": set_pressure_solver_fallback,
            "set_simple_numerical_stabilization": set_simple_numerical_stabilization,
            "set_transport_solver_fallback": set_transport_solver_fallback,
            "sort_poly_mesh_boundary_by_start_face": sort_poly_mesh_boundary_by_start_face,
            "summarize_check_mesh_log": summarize_check_mesh_log,
            "summarize_residual_instability": summarize_residual_instability,
            "analyze_solver_log": analyze_solver_log,
        }

    def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        trace_id: str | None = None,
        action_id: str | None = None,
    ) -> MCPResult:
        action_id = action_id or f"{tool_name}:{uuid4().hex}"
        action = MCPAction(action_id=action_id, tool_name=tool_name, arguments=arguments)
        schema_error = self._validate_action(action)
        if schema_error:
            result = MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[{"type": "schema_error", "message": schema_error}],
            )
        elif tool_name in {
            "validate_case_static",
            "validate_case_modification_legality",
            "validate_openfoam_file_content",
            "validate_fill_scope",
        } and _static_validation_disabled_by_ablation():
            result = MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "findings": [],
                    "ablation": {
                        "disabled": True,
                        "env": "EVO_CFD_DISABLE_STATIC_VALIDATION",
                    },
                },
                diagnostics=[
                    {
                        "type": f"{tool_name}_disabled_by_ablation",
                        "message": f"{tool_name} was requested but skipped for the no-static-validation ablation run.",
                    }
                ],
            )
        else:
            result = self._tools[tool_name](action_id=action_id, **arguments)
        if trace_id and self.trace_store:
            self.trace_store.append_tool_call(trace_id, action, result)
        return result

    def _validate_action(self, action: MCPAction) -> str | None:
        if action.tool_name not in OPENFOAM_MCP_TOOLS:
            return f"unknown OpenFOAM-MCP tool: {action.tool_name}"
        if action.tool_name not in self._tools:
            return f"tool is declared but not registered: {action.tool_name}"
        required = OPENFOAM_MCP_TOOLS[action.tool_name].get("required", [])
        missing = [name for name in required if name not in action.arguments]
        if missing:
            return f"missing required argument(s): {', '.join(missing)}"
        return None


def _static_validation_disabled_by_ablation() -> bool:
    return os.environ.get("EVO_CFD_DISABLE_STATIC_VALIDATION", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
