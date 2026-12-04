# Repair Rhosimplefoam Pressure Control Static Scalar

## Purpose
Normalize malformed rhoSimpleFoam pressure-control entries in system/fvSolution to plain OpenFOAM scalar tokens before runtime repair.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not change boundary conditions, freestream values, temperature, turbulence values, or mesh files.
- Do not use this skill for pressure undershoot after the dictionary parses.

## Validation Requirements
- Run normalize_rhosimplefoam_pressure_controls, then validate_case_static.
- Route later FPEs to downstream thermo or numerical startup skills.
