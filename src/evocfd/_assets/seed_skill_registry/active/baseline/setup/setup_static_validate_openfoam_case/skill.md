# Setup Static Validate Openfoam Case

## Purpose
After constructing a case, inspect and statically validate it before execution.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not edit protected mesh files.

## Validation Requirements
- validate_case_static returns success with no fatal findings
