# Repair Implicit Ami Pressure Solver Bad Cast

## Purpose
Repair implicit AMI pressure-solver bad_cast failures by avoiding GAMG when assembled AMI matrix evidence is present.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not change mesh files
- do not replace all fvSolution controls
- do not apply this skill to ordinary simpleFoam missing p/U entries without AMI bad_cast evidence

## Validation Requirements
- inspect system/fvSolution solvers/p before patching
- confirm the bad_cast stack mentions lduPrimitiveMeshAssembly or faceAreaPairGAMGAgglomeration
- patch only the pressure solver sub-block unless further evidence requires more
- validate_case_static succeeds after the patch
- a follow-up solver run no longer reports the same bad_cast
