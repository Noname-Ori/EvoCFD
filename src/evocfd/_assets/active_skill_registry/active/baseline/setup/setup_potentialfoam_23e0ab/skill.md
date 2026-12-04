# Setup Potentialfoam 23E0Ab

## Purpose
Reuse a validated setup-stage inspection, boundary reconciliation, and static validation pattern.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not override explicit user boundary requirements

## Validation Requirements
- apply setup-stage MCP actions
- validate_case_static returns success
- solver execution should be attempted after successful setup validation
