# Repair Rhosimplefoam Pressure Control Static Scalar

## Purpose
Repair `rhoSimpleFoam` startup failures where `system/fvSolution` pressure-control entries are malformed for OpenFOAM scalar parsing.

This is a structural dictionary skill. It does not change physical boundary conditions, freestream values, turbulence fields, thermophysical properties, or mesh files.

## Typical Symptoms
- `validate_case_static` reports `fvsolution_pressure_control_scalar_invalid`.
- `validate_case_static` reports `fvsolution_pressure_control_duplicate_entry`.
- Solver log reports `Wrong token type - expected scalar value` at `system/fvSolution/SIMPLE/pMin` or `system/fvSolution/SIMPLE/pMax`.
- Generated entries look like `pMax pMax [1 -1 -2 0 0 0 0] 500000;` instead of `pMax 500000;`.

## Diagnostic Checklist
1. Confirm `system/controlDict` has `application rhoSimpleFoam`.
2. Confirm the static finding or log location points to `system/fvSolution` pressure-control entries.
3. Do not reinterpret this as a boundary-condition or turbulence divergence problem until the dictionary parses.
4. Call the deterministic MCP tool and validate again.

## Allowed Modification Scope
May normalize `SIMPLE`, `PIMPLE`, or `PISO` pressure-control entries inside `system/fvSolution`.

## Forbidden Actions
- Do not edit `constant/polyMesh`.
- Do not change boundary conditions.
- Do not change freestream, wall, temperature, or turbulence values.
- Do not use this skill for pressure undershoot or turbulence bounding after the solver starts.

## MCP Tool Guidance
- Use `normalize_rhosimplefoam_pressure_controls`.
- Then use `validate_case_static`.
- Use `read_openfoam_file` only for inspection.

## Validation Requirements
- `pMin`, `pMax`, `pMinFactor`, and `pMaxFactor` are plain scalar tokens after repair.
- `validate_case_static` no longer reports `fvsolution_pressure_control_*` findings.
- Any later FPE should be diagnosed as a downstream numerical issue, not as this static parsing fault.

