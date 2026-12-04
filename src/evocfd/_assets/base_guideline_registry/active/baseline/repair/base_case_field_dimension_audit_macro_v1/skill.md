# Base Case Field Dimension Audit Macro V1

## Purpose
Detect and repair initial-field dimensions that conflict with deterministic field or solver-family contracts before solver execution.

## Pressure Families
- Dynamic pressure: `rho*`, `buoyantPimpleFoam`, `buoyantSimpleFoam`, `interFoam`, `interIsoFoam`, `compressibleInter*`, `driftFluxFoam`, `cavitatingFoam`, `twoPhaseEulerFoam`, `multiphaseEulerFoam`, and `multiphaseInterFoam`.
- Kinematic pressure: `simpleFoam`, `pimpleFoam`, `pisoFoam`, `icoFoam`, `potentialFoam`, `boundaryFoam`, and the `buoyantBoussinesq*` family.
- Unknown solver families have no inferred pressure contract.

## Covered Fields
- Standard contracts apply to bare and phase/group-suffixed fields, including `U.*`, `T.*`, `k.*`, `epsilon.*`, `omega.*`, `nut.*`, `rho.*`, `h.*`, and `e.*`.
- `alpha` and `alpha.*` are dimensionless.
- `alphat` and `alphat.*` use dynamic diffusivity `[1 -1 -1 0 0 0 0]` in compressible context and kinematic diffusivity `[0 2 -1 0 0 0 0]` only when the boundary type establishes that contract.
- `fvDOM` radiation intensity fields `IDefault` and `I<n>` use `[1 0 -3 0 0 0 0]`.

## Allowed Modification Scope
- Change only primitive `dimensions` entries in `0/*`.
- Reconcile every violation that has an explicit field or solver-family contract.
- Preserve `internalField`, `boundaryField`, solver selection, and physical models.

## Forbidden Actions
- Do not infer `phi` or unknown custom-field dimensions.
- Do not assign pressure dimensions for an unknown solver family.
- Do not guess an absolute pressure value.

## Validation
1. Call `reconcile_case_field_dimensions`.
2. Call `validate_case_static`.
3. Require all changed entries to match their recorded contracts.

## Absolute Pressure
For a dynamic-pressure perfect-gas case, non-positive uniform `0/p` is a separate fatal finding. This macro fixes its dimensions but deliberately does not invent a pressure value; use same-field reference or explicit intent evidence.
