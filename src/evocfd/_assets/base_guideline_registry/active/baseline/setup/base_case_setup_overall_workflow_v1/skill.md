## Purpose
Use a conservative OpenFOAM case setup order: understand the requirement, inspect mesh patches, choose solver and physics, build system and constant files, then build 0 fields, validate, and only then run a short smoke test.

## Typical Symptoms
- new case setup
- reference transfer
- static validation before solver

## Diagnostic Checklist
1. Read the user requirement and selected solver.
2. Inspect case and mesh boundary before assigning boundary conditions.
3. Select the turbulence model from the physical scene when the user has not locked it.
4. Check whether a reference case provides solver-family and turbulence-model defaults.
5. Create or patch system, constant, and 0 files in a controlled order.
6. Preserve valid existing dictionary entries unless direct evidence requires a change.
7. Run validate_case_static before executing the solver.

## RANS Model Selection Guidance
- If the user explicitly names a RANS model or a trusted reference case clearly uses one, keep that model unless it conflicts with the selected solver or OpenFOAM version.
- `SpalartAllmaras`: prefer for external aerodynamics, attached boundary layers, flat plates, airfoils, mild separation, TMR/NASA wall-bounded smoke cases, and cases where a robust one-equation model is enough.
- `kOmegaSST`: prefer for adverse pressure gradients, separated wall-bounded flows, airfoils, diffusers, bumps/humps, turbomachinery, and cases needing better near-wall behavior than standard k-epsilon.
- `kOmega`: use mainly for near-wall low-Re style wall-bounded flows when the description or reference asks for it; be cautious for free-stream sensitivity.
- `kEpsilon`, `RNGkEpsilon`, `realizableKE`: use for general industrial internal flows, free shear flows, jets, wakes, mixing layers, recirculating engineering flows, and high-Re wall-function setups where exact near-wall separation is not the main target.
- Low-Re k-epsilon variants such as `LaunderSharmaKE`: use only when the mesh and reference support low-Re near-wall resolution; do not substitute them for wall-function k-epsilon automatically.
- `v2f`: consider for near-wall separated flows when the model is requested or strongly supported by reference data; it has extra fields and should not be guessed for simple smoke runs.
- Reynolds-stress models such as `LRR` or `LaunderGibsonRSTM`: use for strongly anisotropic turbulence, swirling flows, curvature, secondary flows, or when the prompt/reference explicitly asks for RSM; avoid as a default because they need tensor-field setup.

## RANS Model File Contracts
Once a RANS model is selected, generate fields, schemes, and solvers as a bundle:
- `SpalartAllmaras`: `0/nuTilda`, `0/nut`, `div(phi,nuTilda)`, solver/relaxation for `nuTilda`, and `wallDist { method meshWave; }`.
- `kEpsilon`, `RNGkEpsilon`, `realizableKE`, and common k-epsilon variants: `0/k`, `0/epsilon`, `0/nut`, `div(phi,k)`, `div(phi,epsilon)`, and solver/relaxation for `k` and `epsilon`.
- `kOmega` and `kOmegaSST`: `0/k`, `0/omega`, `0/nut`, `div(phi,k)`, `div(phi,omega)`, and solver/relaxation for `k` and `omega`; SST-style models also need wall-distance support.
- `v2f`: `0/k`, `0/epsilon`, `0/v2`, `0/f`, `0/nut`, corresponding `div(phi,...)` entries, solver/relaxation entries, and wall-distance support.
- RSM models: `0/R`, `0/epsilon`, `0/nut`, `div(phi,R)`, `div(phi,epsilon)`, and solver/relaxation for `R` and `epsilon`.
- Compressible RANS cases usually also need `0/alphat` with the compressible thermal diffusivity convention.
- Do not leave stale solver regex groups or relaxation groups for fields from a different model family, such as `omega` in a k-epsilon case or `epsilon` in a k-omega case.

## Relevant Files
- constant/polyMesh/boundary
- system/controlDict
- system/fvSchemes
- system/fvSolution
- constant/*
- 0/*

## Allowed Modification Scope
This is planning guidance only. It does not authorize direct file modification by itself.

## Forbidden Actions
- Do not write mesh files.
- Do not invent physical constants or boundary values without evidence.
- Do not run the solver before static validation unless the workflow explicitly requires it.
- Do not replace stable reference fvSchemes or fvSolution entries during setup just because a generic guideline mentions stability.
- Do not switch the turbulence model during setup when the user or reference has locked it.

## MCP Tool Guidance
- Use inspect_case for a case overview.
- Use inspect_mesh_boundary before writing boundaryField entries.
- Use validate_case_static after setup actions.

## Repair/Setup Plan Requirements
- Prefer small, auditable setup actions.
- Keep reference defaults only when they remain consistent with the current mesh and requirement.
- Treat numerical stabilization guidance as repair-stage advice unless a concrete setup validation error is present.
- If the RANS model is uncertain, state the physical reason for the chosen family and keep the model-specific field bundle internally consistent.

## Validation Requirements
- validate_case_static should report no fatal structural findings before smoke execution.

## Evidence And Limits
This is a base guideline, not trace-derived evidence. It should not override solver-specific skills, user requirements, or valid reference-case settings.
