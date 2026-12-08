## Purpose

Avoid unnecessary and potentially harmful boundary field patching when setting up an OpenFOAM case from a reference, especially when the reference field files already satisfy the user's boundary condition requirements.

## Typical Symptoms

- reconcile_boundary_fields reports no missing patches, no extra patches, and no type mismatches.
- The agent plans to patch boundary fields based solely on user intent without inspecting the current field content.
- A patch_boundary_field call fails with an anonymous nested block error, but the solver still runs successfully.

## Diagnostic Checklist

1. Call `reconcile_boundary_fields` with `apply_missing=true` first.
2. If the report shows no missing patches and no type mismatches, inspect the existing boundary condition types using `read_openfoam_file` on each field file.
3. Compare each patch's boundary condition type (e.g., `fixedValue`, `zeroGradient`, `symmetry`) with the user's requirements.
4. If the types match for all required patches, skip all `patch_boundary_field` calls and proceed to `validate_case_static`.
5. If only a subset of patches differ, patch only those specific patches using the exact mesh patch names.

## Relevant Files

- `0/p`, `0/U`, or any other field files.
- `constant/polyMesh/boundary` (for mesh patch names).

## Allowed Modification Scope

- You may call `patch_boundary_field` only when a concrete mismatch between the current field boundary type and the user requirement is confirmed.
- You may not modify the internal field, dimensions, or FoamFile header.

## Forbidden Actions

- Do not patch boundary fields without first reading the current boundaryField content.
- Do not patch patches that do not exist in the mesh (use mesh patch names, not inferred names like `inlet`/`outlet` unless the mesh actually has those names).

## MCP Tool Guidance

- Use `read_openfoam_file` to obtain the full field file text and extract the boundaryField block.
- Use `inspect_openfoam_dict` to verify the file structure, but note that it may not show nested boundaryField entries.
- Use `reconcile_boundary_fields` to ensure patch coverage before any manual patching.

## Repair/Setup Plan Requirements

- If the field already meets the user's requirements, the plan should contain no `patch_boundary_field` actions.
- If patching is needed, use the mesh patch name (e.g., `left`, `right`) rather than inferred semantic names.

## Validation Requirements

- Execute `validate_case_static` after any boundary field modifications (or after skipping them).
- The solver completion (no fatal errors) confirms that the boundary conditions are valid.

## Evidence And Limits

- This skill was derived from a successful potentialFoam cylinder setup where the reference field files already had the correct boundary condition types for the mesh patches, and an unnecessary patching attempt failed harmlessly.
- The skill is safe for incompressible steady-state solvers where boundary condition types are not solver‑specific beyond the generic OpenFOAM types.
- It does not cover cases where the reference field has a different number of patches or where the mesh boundary has been substituted.
