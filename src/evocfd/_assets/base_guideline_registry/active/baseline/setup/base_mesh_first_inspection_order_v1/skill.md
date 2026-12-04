## Purpose
Use the mesh boundary file as the source of truth before assigning boundary conditions or reconciling fields.

## Typical Symptoms
- boundaryField mismatch
- reference patch names differ from current mesh
- missing or extra patch entries in 0/*

## Diagnostic Checklist
1. Inspect constant/polyMesh/boundary.
2. Record every patch name and patch type.
3. Infer likely roles from names and types, but do not treat names alone as proof.
4. Compare each 0/* boundaryField against the mesh patch set.
5. Preserve regex patch entries such as quoted groups when they already cover the mesh patches.

## Relevant Files
- constant/polyMesh/boundary
- 0/*

## Allowed Modification Scope
Diagnostic only. It guides later patching but does not itself prescribe a specific boundary value.

## Forbidden Actions
- Do not modify constant/polyMesh/boundary by hand.
- Do not copy boundaryField entries from a reference case before mapping patch names.
- Do not expand a valid regex patch group into separate explicit patches unless validation proves the regex cannot be used.

## MCP Tool Guidance
- Use inspect_mesh_boundary first.
- Use validate_case_static to detect missing or extra patch entries.

## Repair/Setup Plan Requirements
- All field boundaryField entries must align with the current mesh patch set before solver execution.

## Validation Requirements
- validate_case_static should not report boundary_field_inconsistent.

## Evidence And Limits
This skill handles program structure, not physical boundary selection. A valid grouped or regex patch entry should be preserved as structure, not treated as missing explicit patches.
