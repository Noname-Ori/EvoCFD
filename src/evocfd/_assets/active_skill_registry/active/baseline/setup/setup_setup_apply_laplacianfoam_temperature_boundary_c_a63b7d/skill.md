# LaplacianFoam Temperature Boundary Condition Setup

## Purpose
Ensure the temperature field (0/T) in a laplacianFoam case has the correct boundary conditions as specified by the user. This skill applies the boundary conditions one patch at a time, reconciles the field with the mesh, and validates the case.

## Typical Symptoms
- The 0/T field exists but may have default or mismatched boundary conditions.
- The user wants specific temperature or flux conditions on certain patches.
- The mesh has patches that are not yet covered by the field's boundaryField.

## Diagnostic Checklist
1. Use `inspect_mesh_boundary` to list all mesh patches and their names.
2. Use `inspect_openfoam_dict` on `0/T` to read the current boundaryField.
3. Compare the current boundaryField with the user's boundary_requirements.
4. Identify any patches that are missing, have wrong types, or need updated values.

## Relevant Files
- `0/T` (the temperature field file)
- Mesh boundary definitions (`constant/polyMesh/boundary`)

## Allowed Modification Scope
- Only modify the `boundaryField` of `0/T` using `patch_boundary_field`.
- May run `reconcile_boundary_fields` to add missing patches or fix type mismatches.

## Forbidden Actions
- Do not alter the `internalField` or `dimensions` of `0/T` unless the user explicitly requests it.
- Do not touch mesh files.
- Do not guess or invent boundary conditions; only use the user's provided boundary_requirements.

## MCP Tool Guidance
- `inspect_mesh_boundary`: use to obtain the list of patch names.
- `inspect_openfoam_dict`: use to examine the current `0/T` content.
- `patch_boundary_field`: for each patch in the user's boundary_requirements, call this tool with `field_relative_path="0/T"`, `patch_name=<patch>`, and `patch_body` containing the OpenFOAM boundary condition (e.g., `type zeroGradient;` or `type fixedValue; value uniform 273.0;`).
- `reconcile_boundary_fields`: call with `apply_missing=true` after all patches have been applied to ensure mesh coverage.
- `validate_case_static`: call after reconciliation to confirm no static errors.

## Repair/Setup Plan Requirements
1. Inspect mesh and field.
2. For each user boundary requirement, apply the patch using `patch_boundary_field`.
3. Reconcile with `reconcile_boundary_fields`.
4. Validate with `validate_case_static`.

## Validation Requirements
- `reconcile_boundary_fields` should report no missing patches and no type mismatches.
- `validate_case_static` should return no findings.

## Evidence And Limits
This skill is derived from a successful setup trace for the `basic/laplacianFoam/flange` tutorial where the user provided explicit boundary conditions (patch1 zeroGradient, patch2 fixedValue 273, patch3 zeroGradient, patch4 fixedValue 573). The procedure generalized to any laplacianFoam case with a temperature field and user boundary requirements. It does not hardcode any physical values, making it safe for any similar case. If the mesh lacks the required patches, the skill will fail and should fall back to the agent asking the user.

## Merged Candidate Evidence

Source proposal: `proposal-setup_repair_field_boundary_anonymous_nested_block_f2490f-88b22cda`

# Skill: Repair Field Boundary Anonymous Nested Block

## Purpose
Diagnose and repair a field file (e.g., 0/T) that contains an anonymous nested block in the `boundaryField` section. This structural error prevents any boundary condition patching using `patch_boundary_field` and must be corrected by rewriting the entire `boundaryField` block with properly named patches that match the mesh.

## Typical Symptoms
- `patch_boundary_field` fails with `dictionary_anonymous_nested_block` or `boundary_field_anonymous_nested_patch_body`.
- The error message indicates that the file "contains an anonymous nested block; a nested dictionary block must have a keyword before '{'"
- The `boundaryField` section starts with an opening brace without a preceding patch name.

## Diagnostic Checklist
1. Use `inspect_openfoam_dict` on the field file to confirm the absence of a keyword before the first `{` in the `boundaryField`.
2. Use `inspect_mesh_boundary` to obtain the list of mesh patch names.
3. Verify that the field file's `internalField` and `dimensions` are correct (they are usually unaffected).

## Relevant Files
- The affected field file (e.g., `0/T`).
- `constant/polyMesh/boundary` (for patch names).

## Allowed Modification Scope
- Rewrite the entire `boundaryField` block with named patches exactly matching the mesh.
- Preserve the `FoamFile`, `dimensions`, and `internalField` entries.
- After rewriting, use `reconcile_boundary_fields` with `apply_missing=true` to ensure all mesh patches are covered.

## Forbidden Actions
- Do not use `patch_boundary_field` on a file that still has an anonymous nested block.
- Do not manually edit the raw file outside of the provided tools.
- Do not delete or modify the `FoamFile` header.

## MCP Tool Guidance
- **inspect_openfoam_dict**: Check the structure of the field file and locate the anonymous block.
- **inspect_mesh_boundary**: Retrieve the exact list of patch names.
- **write_openfoam_file**: Overwrite the field file with a corrected `boundaryField` block. Reconstruct the entire file content, preserving the header and internal field.
- **reconcile_boundary_fields**: Run after the rewrite to add any missing patches automatically.

## Repair/Setup Plan Requirements
1. Inspect the field file to confirm the error.
2. Obtain mesh patch names.
3. Construct a new `boundaryField` with each patch name as a separate named sub-dictionary, containing only the required boundary type and, if applicable, a value. For example:
```
boundaryField
{
    left
    {
        type            fixedValue;
        value           uniform 1;
    }
    right
    {
        type            fixedValue;
        value           uniform 0;
    }
    ...
}
```
4. Rewrite the file using `write_openfoam_file`.
5. Run `reconcile_boundary_fields` with `apply_missing=true`.
6. Validate with `validate_case_static`.

## Validation Requirements
- The field file must be parseable by OpenFOAM after repair.
- `validate_case_static` must report no fatal errors related to that field file.

## Evidence And Limits
- Evidence: This skill is derived from a failed `patch_boundary_field` on `0/T` in a `laplacianFoam` tutorial case (heatConductionTwoBlocks). The error was `dictionary_anonymous_nested_block` and `boundary_field_anonymous_nested_patch_body`.
- Limits: The repair reconstructs the boundaryField from mesh patch names; the actual boundary condition types and values must be supplied by the user or derived from the setup intent. This skill only fixes the structural error; it does not set the correct physics (that is a separate setup step). If the mesh patch list is unavailable, the repair cannot be completed.
