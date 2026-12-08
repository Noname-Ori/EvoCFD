# Repair Perfect Gas Sie From Temperature

## Purpose
Guide perfectGas sensibleInternalEnergy repairs by having the LLM recognize that energy must be derived from current thermophysical state while delegating the actual numeric calculation to MCP tools.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not calculate and write a numeric e value in the LLM plan by hand
- Do not guess Cp, Cv, molecular weight, or reference enthalpy
- Do not change T, p, thermophysical constants, mesh, or turbulence model

## Validation Requirements
- Use validate_case_static to confirm the energy finding
- Use reconcile_perfect_gas_energy_temperature for e/T mismatch
- Use initialize_positive_thermo_internal_energy for non-positive 0/e with valid 0/T
- Use initialize_bounded_thermo_startup_fields only for bounded startup p/T/e repair or missing required 0/e
- Run validate_case_static after the MCP repair
