# Base Phase Mean Velocity Zero Alpha Macro V1

## Purpose
When static evidence proves outletPhaseMeanVelocity references an all-zero phase-fraction field, replace only that velocity patch with zeroGradient.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not edit 0/alpha.*
- Do not edit constant/polyMesh
- Do not change inlet or wall velocity patches

## Validation Requirements
- validate_case_static no longer reports phase_mean_velocity_zero_alpha_risk
- 0/U boundaryField keeps all non-target patches unchanged
- validate_case_modification_legality succeeds after the macro patch
