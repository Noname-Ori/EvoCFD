# Postprocess Boundary Condition Text Consistency Audit V1

## Purpose
After a successful solver run fails postprocess quality checks, first audit the current OpenFOAM boundary-condition files against the original user/source text. If explicit field-level boundary conditions in the text are not matched by the case files, repair those exact mismatches with MCP tools before changing numerical controls, turbulence model, viscosity, freestream velocity, mesh, or reference data.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not change constant/polyMesh or rename mesh patches.
- Do not change RASModel, molecular viscosity nu, freestream velocity U_inf, or reference normalization unless the current files contradict explicit original text.
- Do not change fvSolution/fvSchemes before completing the text-vs-current-boundary audit.
- Do not treat a postprocess mismatch as a reason to invent new physical settings; only enforce settings explicitly stated in the original text or reference spec.
- Do not keep repairing the same physical quantity after a repair worsens the postprocess history; preserve or return to the best observed boundary-consistent state.

## Validation Requirements
- Read or use evidence_packet.case_intent.description/original requirement text before editing. Extract explicit field-level boundary requirements from that text.
- Inspect constant/polyMesh/boundary to confirm actual patch names, types, and physical roles before mapping any text requirement to a file patch.
- Read 0/U, 0/p, 0/nuTilda, and 0/nut. Compare every explicitly stated patch entry with the current boundaryField.
- Patch only field entries that are explicitly stated by the current benchmark text or reference spec. Do not import values, patch names, or wall-treatment choices from another benchmark.
- If the text omits field-level boundary details, report that the boundary text-consistency audit is inconclusive and choose a different diagnosis such as convergence continuation, numerical/scheme quality review, or reference normalization audit.
- After every boundary correction, run validate_case_static. Then rerun solver or continue according to workflow; compare postprocess history only after the corrected boundary state has been executed.
- If no explicit text mismatch is found, state that boundary text consistency passed and choose a different diagnosis such as continue_to_convergence or numerical stabilization.
