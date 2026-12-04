## Purpose
For steady or SIMPLE-like divergence, relaxationFactors can be reduced conservatively when residual or diagnostic evidence shows solver stress.

## Typical Symptoms
- residuals grow
- pressure solver stress
- steady case diverges after a few iterations
- diagnostic recommends SIMPLE numerical stabilization

## Diagnostic Checklist
1. Inspect system/fvSolution.
2. Confirm SIMPLE or relevant algorithm block uses relaxation.
3. Check existing relaxationFactors.
4. Check whether the failing startup values are protected by the requirement or case description.
5. Apply a bounded reduction or use the dedicated stabilization tool when recommended.
6. Validate and rerun.

## Relevant Files
- system/fvSolution

## Allowed Modification Scope
May patch relaxationFactors in system/fvSolution. Should not change boundary conditions, mesh, or physical constants.

## Forbidden Actions
- Do not add arbitrary relaxation to a case without algorithm evidence.
- Do not reduce all factors to near zero.
- Do not combine with unrelated scheme and initial-field changes unless prior attempts justify it.
- Do not change requirement- or description-specified initial values as part of a relaxation repair.
- Do not repeat a relaxation action after it reports no_change or fails to alter the observed failure signature.

## MCP Tool Guidance
- Use inspect_openfoam_dict first.
- Use set_simple_numerical_stabilization when diagnostic evidence recommends it.
- Otherwise patch only relaxationFactors entries that are present or clearly required.

## Repair/Setup Plan Requirements
- Prefer small reductions and preserve existing structure.
- Treat this as numerical stabilization, not a physical repair.
- If initial values are specified by the requirement or case description, use relaxation only as a bounded numerical stabilizer and keep those values unchanged.

## Validation Requirements
- Next run should show improved solver progress or lower residual stress without new static errors.

## Evidence And Limits
Relaxation is not a universal cure. It should be used after structural errors are fixed and before broad physical rewrites.
