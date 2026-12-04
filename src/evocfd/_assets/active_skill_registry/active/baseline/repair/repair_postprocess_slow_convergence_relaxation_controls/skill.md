# Repair Postprocess Slow Convergence Relaxation Controls

## Purpose
Provide bounded numerical-control guidance when postprocess feedback shows a stable but very slow OpenFOAM simpleFoam run: residuals remain above the strict gate, postprocess error is still large, and evidence points to over-conservative SIMPLE relaxation rather than a physical setup contradiction.

## Diagnostic Checklist
- Confirm the solver has completed at least one run and postprocess quality feedback is present.
- Confirm convergence is not strict and residual histories are stalled or improving too slowly.
- Confirm current `system/fvSolution` relaxation factors are visible in evidence.
- Confirm there is no active FPE, NaN, or continuity blow-up.
- Confirm boundary conditions, freestream values, viscosity, turbulence model, and normalization are not being changed.

## Allowed Modification Scope
- Use `raise_field_relaxation_factors` only for `system/fvSolution` relaxation factors when the run is stable but over-damped.
- Prefer moderate one-step targets, for example `p = 0.4`, `U = 0.4-0.5`, and `nuTilda = 0.7` when current values are lower and logs are stable.
- After raising relaxation factors, validate the case and prepare a latest-time continuation. The relaxation edit is only useful if the solver is continued and reassessed.

## Forbidden Actions
- Do not change physical boundary conditions, freestream velocity, viscosity, Reynolds number, turbulence model, mesh, or postprocess normalization.
- Do not use this skill for active divergence; numerical instability diagnostics must handle that first.
- Do not keep applying larger relaxation factors if the next solver run regresses or becomes unstable.

## Validation Requirements
- Run `validate_case_static` after the edit.
- Continue from the latest written time and reassess convergence and postprocess quality.

