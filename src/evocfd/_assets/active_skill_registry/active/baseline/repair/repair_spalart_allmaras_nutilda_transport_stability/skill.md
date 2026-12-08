# Repair Spalart-Allmaras nuTilda Transport Stability

## Purpose
Stabilize `simpleFoam` Spalart-Allmaras RANS cases when runtime evidence shows
the `nuTilda` transport equation is stressed, for example repeated high
iterations, negative `bounding nuTilda` messages, or a floating point exception
after `nuTilda` divergence.

## Diagnostic Checklist
- Confirm the solver is `simpleFoam`.
- Confirm the turbulence model is `SpalartAllmaras` and `0/nuTilda` exists.
- Inspect the solver log for `Solving for nuTilda` iteration limits or
  `bounding nuTilda`.
- Inspect `system/fvSchemes` for `div(phi,nuTilda)` and `wallDist`.
- Inspect `system/fvSolution` for a solver entry covering `nuTilda` and an
  explicit `relaxationFactors/equations/nuTilda` value.

## Allowed Modification Scope
- `system/fvSchemes`: `divSchemes/div(phi,nuTilda)` and `wallDist/method`.
- `system/fvSolution`: solver coverage for existing `0/nuTilda` and
  `relaxationFactors/equations/nuTilda`.

## Forbidden Actions
- Do not change inlet velocity, freestream values, viscosity, or Reynolds number.
- Do not change boundary conditions or the turbulence model.
- Do not edit mesh files.
- Do not change `0/nuTilda` physical values unless a separate same-field startup
  evidence skill applies.
- Do not use generic transport solver fallback before bounded `nuTilda`
  convection and explicit relaxation have been checked.

## MCP Tool Guidance
Use `stabilize_spalart_allmaras_nutilda_transport` first. It normalizes
Spalart-Allmaras `nuTilda` transport numerics without changing physical fields.
Only enable its optional solver fallback after the bounded scheme and relaxation
path has already failed with clear `nuTilda` solver evidence.

## Validation Requirements
- Run `validate_case_static` after the repair.
- Inspect `system/fvSchemes` and `system/fvSolution` changes.
- Run a short solver recheck or continue from a valid full-field checkpoint.
