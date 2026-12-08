## Purpose
Repair OpenFOAM boundaryField mismatches by making every relevant 0 field contain exactly the mesh patch names, using conservative patch types when physical role evidence is limited.

## Typical Symptoms
- validate_case_static reports boundary_field_inconsistent
- validate_case_static reports boundary_condition_required_entry_missing
- validate_case_static reports boundary_condition_required_block_missing
- OpenFOAM reports missing patch field entry
- 0/* has reference patch names not present in the current mesh

## Diagnostic Checklist
1. Inspect mesh boundary and current field files.
2. Identify missing, extra, and renamed patches.
3. Preserve existing valid patch entries.
4. For missing structure, reconcile fields using mesh patches and role evidence.
5. For a boundary condition missing required entries or sub-blocks, patch only the named field/patch and preserve its physical role when the required values are already present elsewhere in the same patch or field.
6. Validate after changes.

## Relevant Files
- constant/polyMesh/boundary
- 0/*

## Allowed Modification Scope
May patch boundaryField entries in 0 files or call reconcile_boundary_fields. Do not modify mesh files.

## Forbidden Actions
- Do not hand-edit constant/polyMesh/boundary.
- Do not assume inlet/outlet/wall physics from patch name alone when the value matters.
- Do not apply a many-field edit unless the validation error covers multiple concrete fields or reconcile_boundary_fields is being used for missing structure only.

## MCP Tool Guidance
- Use inspect_mesh_boundary before edits.
- Use reconcile_boundary_fields for structural missing patch entries.
- Use patch_boundary_field for a specific field and patch when the correct boundary condition is known.
- Use normalize_freestream_boundary_condition when validate_case_static reports a `freestream` patch missing `freestreamBC` and recommends that tool; it should preserve the freestream role and derive values only from same-field evidence.
- For `freestream`, `freestreamVelocity`, `inletOutlet`, `pressureInletOutletVelocity`, and `totalPressure` required-entry findings, prefer patch_boundary_field on the concrete patch over full-field rewrites.

## Repair/Setup Plan Requirements
- Target concrete fields when possible.
- If role evidence is weak, prefer structural reconciliation and leave physical values unchanged.

## Validation Requirements
- validate_case_static should not report boundaryField mismatch or boundary-condition required-entry findings after repair.

## Evidence And Limits
This is structural guidance. It does not prove the physical boundary condition.
