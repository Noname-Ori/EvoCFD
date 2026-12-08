# Repair Perfect Gas Sie From Temperature

## Purpose
Repair perfectGas sensibleInternalEnergy startup fields by deriving e from existing p/T/thermophysicalProperties evidence through deterministic MCP tools, not by guessing numeric energy values.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not invent Cp, Cv, molecular weight, or e values in the LLM plan.
- Do not change user-specified T, p, thermophysical constants, mesh, or turbulence model.

## Validation Requirements
- Use deterministic thermo MCP tools for e/T reconciliation or bounded startup field creation.
- Run validate_case_static after repair and route later FPEs to numerical startup diagnostics.
