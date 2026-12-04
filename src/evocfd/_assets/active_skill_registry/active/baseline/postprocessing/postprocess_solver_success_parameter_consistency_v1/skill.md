# Postprocess Solver Success Parameter Consistency V1

## Purpose
After a successful solver run fails postprocess quality checks, audit explicit user/reference parameters against the local OpenFOAM dictionaries before changing turbulence models or solver controls.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not run before solver execution has succeeded.
- Do not change mesh files.
- Do not change RANS model, viscosity, freestream velocity, wall patch, or normalization values unless they contradict explicit user/reference evidence.
- Do not treat magUInf as the solver inlet velocity; verify 0/U internalField and inlet/outlet boundaryField separately.
- Do not extend solver time or tune numerics before checking direct parameter inconsistency evidence.

## Validation Requirements
- Read or inspect 0/U, constant/transportProperties, constant/turbulenceProperties, system/controlDict, and mesh boundary names before editing.
- Compare explicit U_inf, nu, RASModel, wall patch, and postprocess normalization against the local dictionaries.
- If magUInf matches the reference but 0/U does not, patch 0/U internalField and freestream inlet/outlet boundaryField from explicit U_inf evidence.
- If nu or RASModel contradicts explicit reference/user evidence, patch only the exact dictionary entry.
- If requested wall patch is wrong, use the actual mesh wall patch named by user/reference evidence and rerun postprocess comparison.
- Run validate_case_static after any modification and then rerun postprocess comparison/visualization.
