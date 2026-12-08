# Postprocess Solver Success Parameter Consistency V1

## Purpose
After a successful solver run fails postprocess quality checks, audit explicit user/reference parameters against the local OpenFOAM dictionaries before changing turbulence models or solver controls.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.
- Read the original problem statement or packaged input description when it is available,
  then compare its explicit boundary-condition and field-value statements against the
  current OpenFOAM dictionaries.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.
- If the postprocess diagnosis proves SpalartAllmaras is inactive because `0/nuTilda`
  is uniformly zero, the same repair may add a field-specific `nuTilda` transport
  solver fallback and a conservative `nuTilda` equation relaxation before rerunning.

## Forbidden Actions
- Do not run before solver execution has succeeded.
- Do not change mesh files.
- Do not change RANS model, viscosity, freestream velocity, wall patch, or normalization values unless they contradict explicit user/reference evidence.
- Do not treat magUInf as the solver inlet velocity; verify 0/U internalField and inlet/outlet boundaryField separately.
- Do not extend solver time or tune numerics before checking direct parameter inconsistency evidence, except for the narrow `nuTilda` solver-control safeguard above.

## Validation Requirements
- Read or inspect 0/U, 0/nuTilda, 0/nut, constant/transportProperties,
  constant/turbulenceProperties, system/controlDict, the original input description,
  and mesh boundary names before editing.
- Compare explicit U_inf, nu, RASModel, Spalart-Allmaras freestream `nuTilda`,
  wall patch, boundary-condition roles, and postprocess normalization against the
  local dictionaries.
- If magUInf matches the reference but 0/U does not, patch 0/U internalField and freestream inlet/outlet boundaryField from explicit U_inf evidence.
- If the text explicitly requests SpalartAllmaras and a nonzero `nuTilda` freestream
  seed, but `0/nuTilda` is uniformly zero or has zero freestream patches, patch
  `internalField` and freestream-side boundary entries to the stated value while
  keeping the wall patch fixedValue 0.
- If nu or RASModel contradicts explicit reference/user evidence, patch only the exact dictionary entry.
- If `nuTilda` is patched from zero to a nonzero SpalartAllmaras freestream seed, also keep the repair numerically runnable: use `set_transport_solver_fallback` only for `fields=["nuTilda"]`, optionally lower only `equation_relaxations.nuTilda`, then run `validate_case_static`.
- If requested wall patch is wrong, use the actual mesh wall patch named by user/reference evidence and rerun postprocess comparison.
- Run validate_case_static after any modification and then rerun postprocess comparison/visualization.
