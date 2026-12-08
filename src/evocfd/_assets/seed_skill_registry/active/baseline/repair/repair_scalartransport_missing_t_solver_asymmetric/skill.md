# Repair Scalartransport Missing T Solver Asymmetric

## Purpose
Repair scalarTransportFoam fvSolution solver entries for scalar field T using an asymmetric solver family.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not use PCG for an asymmetric scalarTransportFoam T equation
- do not edit constant/polyMesh files
- do not infer scalar field names without log or 0/ field evidence

## Validation Requirements
- inspect system/fvSolution and current scalar field files before patching
- solvers/T uses an asymmetric solver accepted by OpenFOAM, such as PBiCGStab with DILU when appropriate
- validate_case_static succeeds after the patch
- a follow-up solver run no longer reports missing solvers/T or invalid asymmetric solver type
