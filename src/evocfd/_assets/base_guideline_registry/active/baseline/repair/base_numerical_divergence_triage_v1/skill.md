## Purpose
Before changing a numerically unstable case, classify the likely cause: bad initial fields, inconsistent boundary values, too-large time step, unstable schemes, pressure solver stress, mesh quality, or invalid physical properties.

## Typical Symptoms
- floating point exception
- NaN
- bounding field values
- Courant number blow-up
- pressure solver reaches max iterations
- solver progresses for some steps then fails

## Diagnostic Checklist
1. Call `summarize_residual_instability` on the failing log and inspect `repair_hypotheses`; use this to choose the next single repair direction.
2. Analyze solver log and identify first fatal or warning pattern.
2. Compare current and best-so-far run metrics.
3. Inspect boundary condition health and static validation.
4. Inspect fvSchemes and fvSolution before editing.
5. Check whether initial field magnitudes are specified by the user requirement or case description.
6. If the first failed step shows bounded turbulence fields, negative pressure, or thermophysical inversion failure, audit initial `U`, `p`, `T/e`, `k`, `epsilon`, `omega`, `nut`, and their boundary values against the selected turbulence model and inlet/reference scales.
7. Choose one bounded stabilization direction.

## Relevant Files
- solver log
- 0/*
- system/fvSchemes
- system/fvSolution
- constant/*

## Allowed Modification Scope
Diagnostic by default. It should select a repair direction after a failed or stressed run.
The only write-capable exception is a deterministic static-validation repair with explicit evidence, such as reconciling `0/e` with `0/T` after `validate_case_static` reports `thermophysical_energy_temperature_mismatch`.
Other deterministic pre-triage exceptions are allowed only when `validate_case_static` names the exact tool: `normalize_freestream_boundary_condition` for missing `freestreamBC`, and `normalize_turbulence_positive_initial_fields` for non-positive RAS denominator fields such as `epsilon` or `omega`.
It is also safe to call `normalize_control_dict_duplicate_entries` for duplicate top-level controlDict runtime entries, `normalize_turbulence_transport_numerics` for missing turbulence transport schemes/solvers, and `normalize_const_transport_viscosity` for non-positive `mixture/transport/mu` when validate_case_static recommends them; these are structural or thermophysical-contract repairs and do not choose arbitrary field magnitudes.

## Forbidden Actions
- Do not invent physical constants or initial values.
- Do not change the magnitude of initial U, p, k, epsilon, omega, alpha, T, or related fields when that value is stated in the requirement or case description, unless the user explicitly allows it.
- Do not combine initial field, relaxation, timestep, and scheme changes in one untraceable edit.
- Do not treat a changed error signature as automatically successful.
- Do not apply numerical-stability advice before structural validation and at least one observed solver symptom.
- Do not repeat a no-change stabilization action after the same tool reports it made no effective edit.

## MCP Tool Guidance
- Use `summarize_residual_instability` to convert residuals, pressureControl, Courant, bounding, and FPE evidence into repair hypotheses.
- Use analyze_solver_log for fatal pattern and progress metrics.
- Use inspect_boundary_condition_health for boundary risks.
- Use inspect_initial_fields and inspect_numerical_settings before changing field magnitudes or numerical controls.
- Use inspect_openfoam_dict/read_openfoam_file for numerical dictionaries.
- Always run or consult validate_case_static before generic timestep, scheme, or relaxation changes when a thermal/compressible case diverges.
- If validate_case_static reports `thermophysical_energy_temperature_mismatch`, call `reconcile_perfect_gas_energy_temperature` before numerical-stability tuning. This is a deterministic OpenFOAM thermodynamics contract repair for `hConst + perfectGas + sensibleInternalEnergy`; it computes `0/e` from the current `0/T` profile, `Cp`, `molWeight`, `Tref`, and `Href`.
- If validate_case_static reports a missing `freestreamBC` with recommended tool `normalize_freestream_boundary_condition`, call that tool before solver rerun; it may only derive values from the same field or patch.
- If validate_case_static reports `turbulence_initial_field_nonpositive` with recommended tool `normalize_turbulence_positive_initial_fields`, call that tool before broader numerical tuning; it is a smoke-startup floor for model denominator fields, not permission to rescale stated turbulence magnitudes.
- If validate_case_static reports `turbulence_model_name_alias`, call `normalize_turbulence_model_names` before solver rerun; this maps unsupported or prose-like model tokens to OpenFOAM model names and does not change the selected turbulence family.
- If validate_case_static reports `control_dict_duplicate_top_level_entry`, call `normalize_control_dict_duplicate_entries` before changing runtime controls; this preserves OpenFOAM's effective last value and removes shadowed entries so later patches take effect.
- If validate_case_static reports `fvschemes_missing_turbulence_transport_div_scheme` or `fvsolution_missing_turbulence_transport_solver`, call `normalize_turbulence_transport_numerics` before rerun; it fills only required k/epsilon/omega/nuTilda transport entries for the active turbulence model and existing 0/ fields.
- If validate_case_static reports `thermophysical_const_transport_nonpositive_mu` with recommended tool `normalize_const_transport_viscosity`, call that tool before solver rerun. This is limited to `transport const` thermophysical cases where RAS/LES or wall functions require positive molecular viscosity; it must not be generalized to laminar inviscid rhoCentralFoam tutorials where `mu 0` is intentional.
- If a transient compressible smoke run fails on the first step with very high Courant number and a thermophysical inversion error, use `set_solver_smoke_controls` to lower `deltaT`, `maxCo`, and optionally `maxDeltaT` before changing physical initial fields. For `rhoCentralFoam` nozzle/jet smoke cases, values on the order of `delta_t=1e-7`, `max_co=0.05`, and `max_delta_t=1e-6` are a conservative diagnostic starting point when the original first step produced `Co >> 1`.
- If `summarize_residual_instability` reports `compressible_pressure_thermo_overshoot`, audit absolute pressure, back-pressure/freestream boundary roles, and T/e/h consistency before generic relaxation or turbulence-model changes.
- If it reports `turbulence_startup_bounding`, verify model-required field contracts, patch roles, and whether turbulence magnitudes were guessed; use bounded numerics first when physical values were explicitly specified.
- Do not use `reconcile_perfect_gas_energy_temperature` when the static finding is absent; if the contract is not fully determined, continue with diagnostic triage rather than guessing physical values.

## Repair/Setup Plan Requirements
- Pick the smallest evidence-backed stabilization path.
- If description-specified initial values are present, prefer non-physical stabilization directions first: solver fallback, bounded or limited schemes, relaxation factors, or timestep/control adjustment when supported by evidence.
- Use initial-field edits only for missing fields, mechanical inconsistency, same-field boundary/internal mismatch, unspecified values, or explicit user permission.
- When the first time step immediately blows up turbulence variables, pressure, or thermo inversion, treat physically inconsistent or unspecified initial fields as a primary repair candidate. Edit only the implicated field family in one attempt, derive values from explicit case evidence when available, and re-run static validation plus a smoke solver test.
- For `rhoCentralFoam` thermophysical smoke runs, if static validation passes, positive `mu` has been repaired or confirmed, and RAS/LES startup still causes immediate turbulence bounding or negative-temperature thermophysical inversion, consider a diagnostic laminar smoke run with `set_laminar_turbulence_for_compressible_smoke` only when the user description does not require turbulent/RANS physics. Treat this as a smoke executability repair, not as a claim that the final physical model is laminar.
- Preserve changes that increased solver progress unless a later error proves they caused regression.

## Validation Requirements
- A subsequent repair should improve steps, reach End, or remove the primary fatal signature without introducing structural errors.
- For initial-field repairs, success requires more than a changed fatal line: compare first-step residuals, bounding warnings, Courant numbers, and simulation time reached.

## Evidence And Limits
This base skill tells the agent how to think after a numerical symptom appears. It is not setup-stage permission to preemptively alter schemes or solver controls.
