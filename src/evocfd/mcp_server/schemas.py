from __future__ import annotations

OPENFOAM_MCP_TOOLS: dict[str, dict[str, object]] = {
    "list_mcp_tools": {
        "description": "List available OpenFOAM-MCP tools and required arguments.",
        "required": [],
    },
    "inspect_case": {
        "description": "Inspect OpenFOAM case structure without modifying files.",
        "required": ["case_path"],
    },
    "infer_tmr_postprocess_targets": {
        "description": "Infer post-processing quantity families from standardized postprocess_requests, or from the case description and case hints when no requests are supplied, without modifying files.",
        "required": ["case_path"],
    },
    "upsert_openfoam_postprocessing": {
        "description": "Insert or update safe OpenFOAM post-processing functionObjects in system/controlDict for standardized postprocess_requests or supplied targets. Geometry-specific force coefficients and sampling are skipped unless required inputs are supplied.",
        "required": ["case_path"],
    },
    "collect_postprocessing_outputs": {
        "description": "Collect generated postProcessing files and group them by functionObject without modifying the case.",
        "required": ["case_path"],
    },
    "assess_openfoam_convergence": {
        "description": "Parse a solver log and write convergence_assessment.json, separating solver completion from residual convergence.",
        "required": ["case_path"],
    },
    "extract_openfoam_postprocessing_results": {
        "description": "Parse supported OpenFOAM postProcessing files into a normalized postprocess_results.json with scalar metrics and series.",
        "required": ["case_path"],
    },
    "compare_postprocessing_results": {
        "description": "Compare normalized postprocess_results.json against supplied reference_spec. quality_mode='strict' enforces tolerances; quality_mode='trend' treats scalar/series magnitude errors as advisory and fails only missing curves or qualitative trend/shape mismatches.",
        "required": ["case_path", "reference_spec"],
    },
    "render_postprocessing_report": {
        "description": "Render normalized postprocessing results or reference-comparison JSON into a concise Markdown report for visualization and review.",
        "required": ["case_path"],
    },
    "render_postprocessing_visualization": {
        "description": "Render standard postprocessing, convergence, and comparison JSON artifacts into a simple SVG plot.",
        "required": ["case_path"],
    },
    "prepare_solver_continuation_from_latest_time": {
        "description": "Prepare a completed but insufficiently converged run to continue from the latest local numeric time directory. Updates system/controlDict runtime controls and, when residual_threshold is supplied, synchronizes system/fvSolution SIMPLE/PIMPLE/PISO residualControl plus matching solver tolerance/relTol entries so OpenFOAM linear solvers do not stop earlier than the external convergence gate.",
        "required": ["case_path"],
    },
    "apply_komega_sst_rans_template": {
        "description": "Switch a single-phase RAS case to a kOmegaSST-compatible template by updating turbulenceProperties, creating 0/omega, adding wallDist, and covering omega in fvSchemes/fvSolution. Intended for evidence-gated external aero or adverse-pressure-gradient RANS setup/repair.",
        "required": ["case_path"],
    },
    "inspect_mesh_boundary": {
        "description": "Parse constant/polyMesh/boundary and return patch metadata.",
        "required": ["case_path"],
    },
    "sort_poly_mesh_boundary_by_start_face": {
        "description": "Sort constant/polyMesh/boundary patch blocks by numeric startFace without changing patch contents or mesh face files.",
        "required": ["case_path"],
    },
    "inspect_openfoam_dict": {
        "description": "Inspect OpenFOAM dictionary entries, blocks, nested entries, and FoamFile class.",
        "required": ["case_path", "relative_path"],
    },
    "inspect_initial_fields": {
        "description": "Summarize 0/* field dimensions, internalField values, and boundaryField patch entries for numerical-stability diagnosis.",
        "required": ["case_path"],
    },
    "inspect_numerical_settings": {
        "description": "Summarize controlDict runtime controls, fvSchemes blocks, fvSolution solvers, SIMPLE/PIMPLE/PISO settings, and relaxation factors.",
        "required": ["case_path"],
    },
    "inspect_boundary_condition_health": {
        "description": "Inspect mesh patch roles against 0/* boundary conditions and report generic numerical-risk patterns such as inlet velocity zeroGradient, outlet pressure ambiguity, and wall turbulence zeroGradient.",
        "required": ["case_path"],
    },
    "inspect_control_dict_functions": {
        "description": "Inspect system/controlDict functions blocks and sampled.* references without modifying files.",
        "required": ["case_path"],
    },
    "remove_control_dict_functions": {
        "description": "Remove optional post-processing functionObjects from system/controlDict. With no names it removes the entire functions block; function_names removes selected direct objects; preserve_names keeps selected direct objects and removes the rest.",
        "required": ["case_path"],
    },
    "infer_patch_roles": {
        "description": "Infer semantic roles such as inlet, outlet, wall, empty, symmetry, or cyclic from mesh patches.",
        "required": ["case_path"],
    },
    "reconcile_boundary_fields": {
        "description": "Compare field boundaryField patches against mesh patches and optionally add missing patches. Use after create_field_file so every field covers the mesh boundary.",
        "required": ["case_path"],
    },
    "create_field_file": {
        "description": "Create a structured OpenFOAM field file from dimensions, internalField, and boundaryField bodies. boundary_field may be a patch-name mapping or a complete OpenFOAM boundaryField block. Follow with reconcile_boundary_fields(apply_missing=true) to enforce mesh patch coverage.",
        "required": ["case_path", "field_name", "foam_class", "dimensions", "internal_field", "boundary_field"],
    },
    "find_reference_field_file": {
        "description": "Find trustworthy reference field files for a missing initial field. Prefer source_case_path, 0.orig/0.org, or same-case time directories before any field reconstruction.",
        "required": ["case_path", "field_name"],
    },
    "copy_field_file_from_reference": {
        "description": "Copy a field file from a trusted reference path into the target case, preserving exact physical values and reporting boundary compatibility.",
        "required": ["case_path", "reference_file"],
    },
    "clean_case_outputs": {
        "description": "List or remove generated outputs such as time directories, logs, processor directories, and postProcessing.",
        "required": ["case_path"],
    },
    "read_openfoam_file": {
        "description": "Read a file inside a case using a relative path.",
        "required": ["case_path", "relative_path"],
    },
    "write_openfoam_file": {
        "description": (
            "Write a non-mesh file inside a case, with backup when overwriting. "
            "For an existing 0/, system/, or constant/ OpenFOAM file, prefer patch tools; "
            "use allow_existing_file_rewrite=true with rewrite_justification only when the existing file is "
            "structurally corrupted or cannot be repaired by entry/block patch tools."
        ),
        "required": ["case_path", "relative_path", "content"],
    },
    "validate_openfoam_file_content": {
        "description": "Validate one proposed OpenFOAM file content before writing it, including dictionary braces, boundaryField mesh coverage, patch type compatibility, and required value entries.",
        "required": ["case_path", "relative_path", "content"],
    },
    "validate_case_static": {
        "description": "Run lightweight static checks before solver execution.",
        "required": ["case_path"],
    },
    "validate_case_modification_legality": {
        "description": "Validate that recent MCP edits left the case in a legal OpenFOAM dictionary/field state before continuing repair or setup.",
        "required": ["case_path"],
    },
    "validate_fill_scope": {
        "description": "Check generated values against a finite OpenFOAM version fill scope.",
        "required": ["case_path", "schema_path"],
    },
    "patch_dictionary_entry": {
        "description": "Replace or append a primitive OpenFOAM dictionary entry.",
        "required": ["case_path", "relative_path", "key", "value"],
    },
    "reconcile_field_dimensions": {
        "description": "Repair a uniquely identified field dimension mismatch and optionally all other deterministic case-level dimension contract violations.",
        "required": ["case_path", "found_dimensions", "expected_dimensions"],
    },
    "reconcile_case_field_dimensions": {
        "description": "Repair all 0/* dimension entries that conflict with deterministic field and solver-family contracts.",
        "required": ["case_path"],
    },
    "reconcile_perfect_gas_energy_temperature": {
        "description": "For perfectGas sensibleInternalEnergy cases with uniform or scalar-list 0/T and 0/e, align 0/e with deterministic hConst thermodynamics when static validation reports an energy-temperature mismatch. Refuses to write non-positive startup e values.",
        "required": ["case_path"],
    },
    "initialize_positive_thermo_internal_energy": {
        "description": "For perfectGas sensibleInternalEnergy startup failures, set non-positive 0/e internalField to positive Cv*T from the existing 0/T and thermophysicalProperties. Does not change T, thermophysical constants, boundary conditions, or turbulence model.",
        "required": ["case_path"],
    },
    "initialize_bounded_thermo_startup_fields": {
        "description": "For perfectGas compressible startup failures, lift non-positive 0/p and 0/T internalField values to bounded positive startup floors and create or repair 0/e from the thermophysical contract. Does not change turbulence model or mesh.",
        "required": ["case_path"],
    },
    "patch_dictionary_block": {
        "description": "Replace or append a named OpenFOAM dictionary block. block_name may be a nested path such as solvers/pcorrFinal. Optional replace_block=true disables the fvSchemes entry-merge compatibility mode and strictly replaces the block body.",
        "required": ["case_path", "relative_path", "block_name", "block_body"],
    },
    "remove_dictionary_block": {
        "description": "Remove one named OpenFOAM dictionary block. block_name may be a nested path such as functions/probes1.",
        "required": ["case_path", "relative_path", "block_name"],
    },
    "remove_missing_zone_fvoptions": {
        "description": "Remove all direct system/fvOptions or constant/fvOptions blocks whose selectionMode is cellZone and whose cellZone is absent from constant/polyMesh/cellZones. Does not edit mesh files or guess replacement zones.",
        "required": ["case_path"],
    },
    "ensure_pressure_reference_cell": {
        "description": "Add or move pRefCell/pRefPoint and pRefValue into SIMPLE/PIMPLE/PISO blocks when static validation proves a pressure reference is needed.",
        "required": ["case_path"],
    },
    "remove_stale_refinement_level_files": {
        "description": "Move stale constant/polyMesh/cellLevel or pointLevel files aside when their declared list length differs from the current mesh cell or point count. Does not touch matching level files.",
        "required": ["case_path"],
    },
    "remove_orphan_initial_field_files": {
        "description": "Move statically proven orphan 0/ field files aside when validation has shown they are inherited extras with mesh-boundary failures and no solver/model references.",
        "required": ["case_path", "field_paths"],
    },
    "normalize_openfoam2406_porosity_fvoptions": {
        "description": "Normalize narrow legacy porosity fvOptions patterns for OpenFOAM v2406, including explicitFixedCoeff aliases and misplaced selectionMode/cellZone entries.",
        "required": ["case_path"],
    },
    "normalize_turbulence_model_names": {
        "description": "Normalize unambiguous turbulence model aliases such as 'standard k-epsilon' or 'k-omega SST' to OpenFOAM model words such as kEpsilon or kOmegaSST.",
        "required": ["case_path"],
    },
    "normalize_fvsolution_relaxation_factors_alias": {
        "description": "Expand system/fvSolution relaxationFactors { $relaxationFactors-* } aliases into a canonical relaxationFactors block without changing relaxation values.",
        "required": ["case_path"],
    },
    "normalize_rhosimplefoam_pressure_controls": {
        "description": "Normalize rhoSimpleFoam SIMPLE/PIMPLE/PISO pressure-control entries in system/fvSolution, including malformed pMin/pMax scalar values, legacy rhoMin/rhoMax limits, and missing pressure references when deterministic 0/p evidence exists.",
        "required": ["case_path"],
    },
    "normalize_control_dict_duplicate_entries": {
        "description": "Remove shadowed duplicate top-level runtime entries from system/controlDict while preserving the effective last OpenFOAM value.",
        "required": ["case_path"],
    },
    "materialize_thermal_shell_initial_fields": {
        "description": "Create missing 0/finite-area/Ts_<region> and h_<region> fields required by compressible::thermalShell boundaries from existing region, temperature, and thickness evidence.",
        "required": ["case_path"],
    },
    "materialize_fvdom_radiation_intensity_field": {
        "description": "Create missing 0/IDefault for fvDOM radiation with deterministic radiation-intensity dimensions and greyDiffusiveRadiation boundaries.",
        "required": ["case_path"],
    },
    "normalize_compressible_alphat_wall_functions": {
        "description": "Replace non-namespaced alphatWallFunction with compressible::alphatWallFunction in thermophysical cases.",
        "required": ["case_path"],
    },
    "normalize_const_transport_viscosity": {
        "description": "Repair non-positive const transport mu in turbulent or wall-function thermophysical cases when air-like perfect-gas evidence makes a positive viscosity deterministic.",
        "required": ["case_path"],
    },
    "normalize_setfields_perfect_gas_energy": {
        "description": "For perfectGas sensibleInternalEnergy cases, add matching volScalarFieldValue e entries next to setFieldsDict T assignments when e is absent from the same setFields value list.",
        "required": ["case_path"],
    },
    "normalize_acmi_turbulence_constraint_patches": {
        "description": "Remove explicit cyclicACMI/empty constraint patch blocks from RAS turbulence fields and add caseDicts/setConstraintTypes so OpenFOAM provides constraint patchFields.",
        "required": ["case_path"],
    },
    "remove_dictionary_include": {
        "description": "Remove an exact case-local #include directive, optionally limited to one named dictionary block.",
        "required": ["case_path", "relative_path", "include_name"],
    },
    "patch_boundary_field": {
        "description": "Replace or append one patch block inside a field boundaryField.",
        "required": ["case_path", "field_relative_path", "patch_name", "patch_body"],
    },
    "normalize_boundary_field_nested_patch_bodies": {
        "description": "Flatten anonymous nested dictionaries at the start of 0/* boundaryField patch bodies, preserving existing primitive entries without inventing values.",
        "required": ["case_path"],
    },
    "normalize_boundary_patch_required_values": {
        "description": "Fill missing required boundary patch value-like entries from existing same-field evidence such as internalField, value, or p0. Does not invent physical values.",
        "required": ["case_path"],
    },
    "normalize_boundary_patch_type_shorthand": {
        "description": "Convert malformed boundary patch bodies that contain a bare patchField type word, such as fixedValue;, into explicit type fixedValue; entries.",
        "required": ["case_path"],
    },
    "normalize_thermo_psi_boundary_fields": {
        "description": "In thermophysical pressure fields, replace waveTransmissive/totalPressure psi psi entries with psi thermo:psi when the registered thermo object name is required.",
        "required": ["case_path"],
    },
    "normalize_alpha_contact_angle_boundary": {
        "description": "Fill missing required limit entries on alphaContactAngle-family alpha.* boundary patches without changing contact-angle values.",
        "required": ["case_path"],
    },
    "normalize_cyclic_acmi_patch_order": {
        "description": "Move explicit non-overlap patch blocks before cyclicACMI patch blocks that reference them when no initial value is supplied.",
        "required": ["case_path"],
    },
    "normalize_freestream_boundary_condition": {
        "description": "Add missing freestreamBC sub-blocks to freestream boundary patches using only same-field evidence such as freestreamValue, value, or internalField.",
        "required": ["case_path"],
    },
    "normalize_invalid_freestream_patch_types": {
        "description": "Replace unsupported generated freestream-derived patchField names such as freestreamTemperature or freestreamTurbulenceIntensity with generic freestream plus a freestreamBC fixedValue block from same-field value evidence.",
        "required": ["case_path"],
    },
    "normalize_turbulence_positive_initial_fields": {
        "description": "Lift non-positive epsilon/omega RAS denominator initial fields and non-positive fixedValue boundaries to a tiny positive smoke floor when static validation proves a startup division contract violation.",
        "required": ["case_path"],
    },
    "normalize_turbulence_transport_numerics": {
        "description": "Add missing divSchemes and fvSolution solver entries for existing k/epsilon/omega/nuTilda fields required by an explicit RAS/LES turbulence model.",
        "required": ["case_path"],
    },
    "stabilize_spalart_allmaras_nutilda_transport": {
        "description": "Apply bounded numerical controls for Spalart-Allmaras nuTilda transport: ensure bounded div(phi,nuTilda), wallDist and solver coverage, and explicit nuTilda equation relaxation without changing physical fields, freestream values, boundary conditions, turbulence model, or viscosity.",
        "required": ["case_path"],
    },
    "materialize_openfoam_include_file": {
        "description": "Materialize missing case-local #include targets from an existing trusted include source, such as copying 0.orig/include to 0/include or vice versa.",
        "required": ["case_path"],
    },
    "normalize_nonwall_wall_function_patch_types": {
        "description": "Downgrade wall-function patchFields on mesh patches whose mesh type is not wall, preserving existing values where needed.",
        "required": ["case_path"],
    },
    "remove_boundary_patch_entry": {
        "description": "Remove one primitive entry from one patch block inside a field boundaryField, for narrow repairs such as deleting cyclicAMI useImplicit on vector fields.",
        "required": ["case_path", "field_relative_path", "patch_name", "entry_name"],
    },
    "remove_boundary_patch_block": {
        "description": "Remove one explicit patch block from a field boundaryField while preserving includes and other patches.",
        "required": ["case_path", "field_relative_path", "patch_name"],
    },
    "probe_openfoam_environment": {
        "description": "Probe availability of common OpenFOAM solver executables.",
        "required": [],
    },
    "run_openfoam_solver": {
        "description": "Run an OpenFOAM solver for a case and collect the log. Set disable_function_objects=true for smoke runs that should validate the main solver without executing optional functionObjects.",
        "required": ["case_path"],
    },
    "lock_solver_application": {
        "description": "Pin system/controlDict application to the user-confirmed or workflow-selected solver so later repairs cannot silently drift solver identity.",
        "required": ["case_path", "solver"],
    },
    "set_solver_smoke_controls": {
        "description": "Patch system/controlDict runtime controls for short smoke execution, preserving a backup and recording original values. Optional controls include endTime, deltaT, maxCo, maxDeltaT, writeInterval, and maxSteps.",
        "required": ["case_path"],
    },
    "set_simple_numerical_stabilization": {
        "description": "Apply bounded SIMPLE numerical-stability controls in system/fvSolution: lower p/equation relaxation and raise nNonOrthogonalCorrectors without changing physical fields or schemes.",
        "required": ["case_path"],
    },
    "set_field_relaxation_factors": {
        "description": "Lower selected SIMPLE relaxation factors for named fields, such as rhoSimpleFoam transonic startup controls for p/rho/U/e/nuTilda, without changing physical field values.",
        "required": ["case_path"],
    },
    "raise_field_relaxation_factors": {
        "description": "Raise selected SIMPLE relaxation factors for stable but over-damped slow convergence, without changing physical fields, boundary conditions, freestream values, viscosity, or schemes.",
        "required": ["case_path"],
    },
    "set_internal_field_from_boundary_value": {
        "description": "Set one 0/<field> internalField from an existing boundary value on the same field, for bounded startup initialization without inventing physical values. Zero values require explicit allow_zero_value=true.",
        "required": ["case_path", "field_name", "patch_name"],
    },
    "set_laminar_turbulence_for_compressible_smoke": {
        "description": "For rhoCentralFoam thermophysical smoke repair after runtime evidence shows RAS/LES startup instability and turbulence is not user-required, switch constant/turbulenceProperties to simulationType laminar without changing initial fields.",
        "required": ["case_path"],
    },
    "set_limit_velocity_startup_guard": {
        "description": "Add or reuse an active constant/fvOptions limitVelocity guard for compressible/high-speed startup smoke repair after velocity, pressure, or thermophysical runaway evidence. It does not change physical boundary or initial values.",
        "required": ["case_path"],
    },
    "set_limit_temperature_startup_guard": {
        "description": "Add or reuse an active system/fvOptions limitTemperature guard for compressible thermophysical startup, bounding T without changing user-specified initial or boundary values.",
        "required": ["case_path"],
    },
    "set_limited_nonorthogonal_schemes": {
        "description": "Apply bounded fvSchemes stabilization for severe non-orthogonal meshes, turbulence-scalar bounding, or transonic compressible startup stress by limiting laplacian/snGrad correction schemes and optionally using bounded upwind for div(phi,U), compressible pressure/energy fluxes, or existing turbulence transport div(phi,field) entries.",
        "required": ["case_path"],
    },
    "set_pressure_solver_fallback": {
        "description": "For pressure-solver FPE stacks pointing into GAMG/symGaussSeidel, switch pressure GAMG solver blocks in system/fvSolution to a conservative fallback without changing physical fields. Default symmetric pressure fallback is PCG/DIC; matrix_type='asymmetric' uses PBiCGStab/DILU for transonic rhoSimpleFoam or runtime asymmetric-matrix evidence. With include_dilu_pressure=true, also repairs pressure blocks using DILU after runtime logs explicitly report an unknown symmetric matrix preconditioner.",
        "required": ["case_path"],
    },
    "set_transport_solver_fallback": {
        "description": "For evidence-bounded non-pressure transport solver instability, switch existing U/k/epsilon/omega/nuTilda/e/h/T smoothSolver blocks in system/fvSolution to PBiCGStab/DILU and prune stale regex solver tokens.",
        "required": ["case_path"],
    },
    "normalize_fvsolution_solver_blocks": {
        "description": "Normalize clearly invalid fvSolution solver/preconditioner blocks, splitting combined tokens such as DILUPBiCGStab and replacing DILU on symmetric PCG blocks without changing physical fields, schemes, or relaxation.",
        "required": ["case_path"],
    },
    "normalize_fvsolution_model_solver_fields": {
        "description": "Prune missing model-incompatible turbulence fields such as omega, epsilon, or nuTilda from fvSolution regex solver keys when the turbulence model explicitly uses a mutually exclusive variable family. Does not create fields or change physical values.",
        "required": ["case_path"],
    },
    "run_openfoam_utility": {
        "description": "Run a whitelisted OpenFOAM utility such as makeFaMesh, blockMesh, checkMesh, or writeCellCentres for a case and collect the log. The writeCellCentres option runs postProcess -func writeCellCentres -latestTime.",
        "required": ["case_path", "utility"],
    },
    "summarize_check_mesh_log": {
        "description": "Parse a checkMesh log into mesh-quality metrics, failed-check count, and numerical-risk flags.",
        "required": ["log_path"],
    },
    "analyze_solver_log": {
        "description": "Extract structured failure signatures from a solver log.",
        "required": ["log_path"],
    },
    "summarize_residual_instability": {
        "description": "Extract residual, continuity-error, high-iteration, NaN/Inf, and FPE evidence from a solver log for numerical-stability diagnosis.",
        "required": ["log_path"],
    },
}
