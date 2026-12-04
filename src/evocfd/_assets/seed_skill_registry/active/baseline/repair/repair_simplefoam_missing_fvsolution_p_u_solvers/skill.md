# Repair Simplefoam Missing Fvsolution P U Solvers

## Purpose
Repair missing simpleFoam fvSolution solver entries for incompressible pressure/velocity fields and any current turbulence fields required by 0/* files or residualControl.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit constant/polyMesh files
- do not add solver entries for fields that are absent from the current 0/ directory
- do not omit k, epsilon, omega, or related turbulence fields when current 0/ files or residualControl require them
- do not use this skill for scalarTransportFoam T solver entries
- do not use GAMG blindly when AMI assembled-matrix bad_cast evidence is present

## Validation Requirements
- inspect system/fvSolution and the current 0/ field files before patching
- system/fvSolution keeps a top-level solvers block
- all added solver entries correspond to current field files, residualControl entries, or the triggering log entry
- validate_case_static succeeds after the patch
- a follow-up solver run no longer reports the same missing fvSolution solver entry
