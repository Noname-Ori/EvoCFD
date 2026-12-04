# Repair Rans Turbulence Positive Startup Fields

## Purpose
Repair RANS startup FPE or bounding failures caused by zero or placeholder turbulence internalField values by copying existing positive same-field boundary evidence into internalField.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not invent turbulence magnitudes.
- Do not copy values between different fields.
- Do not change turbulence model or physical boundary values in this repair.

## Validation Requirements
- Record failing fields and source patch/value key.
- Use set_internal_field_from_boundary_value only with same-field positive evidence.
- Run validate_case_static and a short smoke recheck.
