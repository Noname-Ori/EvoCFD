# Repair Rhosimplefoam Transonic Asymmetric Startup

## Purpose
Stabilize early rhoSimpleFoam transonic or supersonic smoke startup failures using bounded numerical guards after thermo/static issues are repaired.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not change physical boundary values to hide divergence.
- Do not use PCG/DIC when evidence says the pressure matrix is asymmetric.
- Do not treat a 10-step smoke pass as physical convergence.

## Validation Requirements
- Repair thermo non-positive fields before numerical guards.
- Prefer pressure solver fallback, limitVelocity, and bounded schemes before changing physical values.
- Run validate_case_static and short rhoSimpleFoam smoke recheck.
