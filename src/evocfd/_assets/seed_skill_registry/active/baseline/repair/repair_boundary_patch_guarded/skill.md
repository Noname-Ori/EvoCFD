# Repair Boundary Patch Guarded

## Purpose
Repair boundary condition mismatches only after inspecting mesh patch evidence.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not change patch type without mesh boundary evidence

## Validation Requirements
- validate_case_static no longer reports boundary_field_inconsistent
