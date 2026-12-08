# Repair Dictionary Parse Error 3F75F6

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available
