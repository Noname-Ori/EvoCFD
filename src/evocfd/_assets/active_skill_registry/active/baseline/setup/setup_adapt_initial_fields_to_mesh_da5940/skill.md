## Purpose

To adapt initial field files from a reference OpenFOAM case to a new mesh with different boundary patch names, ensuring correct boundary condition types for each patch based on its role.

## Typical Symptoms

- When setting up a case from a reference, `validate_case_static` reports fatal errors like `field is missing mesh patches` and `field contains patches not present in mesh`.
- The solver may fail due to unknown patches.

## Diagnostic Checklist

1. Run `inspect_mesh_boundary` to list the current mesh patches and their types.
2. Run `infer_patch_roles` to get semantic roles (inlet, outlet, wall, symmetry, empty, etc.).
3. Read the reference field files (using `read_openfoam_file`) to see the boundary condition types used for each old patch.
4. For each required field (U, p, T, k, epsilon, nut, alphat, tracer0, etc.), determine the appropriate boundary condition type for each new patch based on its role. Typical assignments:
   - Inlet: fixedValue for U, T; zeroGradient for p; turbulentIntensityKineticEnergyInlet for k; turbulentMixingLengthDissipationRateInlet for epsilon; calculated for nut.
   - Outlet: zeroGradient for U; inletOutlet for T; fixedValue for p (gauge pressure); zeroGradient for k, epsilon; calculated for nut.
   - Wall: noSlip for U; zeroGradient for p, T; zeroGradient or wall functions for k, epsilon; choose the `nut` wall function from the trusted reference or solver/turbulence-model evidence. Do not treat `nutUWallFunction` as a universal default, especially for compressible solvers where `nutkWallFunction` or another model-specific wall function may be required.
   - Symmetry: symmetry.
   - Empty: empty.
5. Use the reference values as initial guesses for fixedValue conditions, but verify against the user's problem description.

## Relevant Files

- `0/U`, `0/p`, `0/T`, `0/k`, `0/epsilon`, `0/nut`, `0/alphat`, `0/tracer0` – any field file that needs to be adapted.

## Allowed Modification Scope

- Writing new field files with corrected `boundaryField` blocks.
- Do not alter mesh files or constant dictionaries.

## Forbidden Actions

- Do not write field files without first inspecting the mesh boundary and inferring patch roles.
- Do not hardcode physical values (inlet velocities, temperatures, turbulence parameters) without confirming with the user.

## MCP Tool Guidance

- `inspect_mesh_boundary`: get patch names and types.
- `infer_patch_roles`: determine semantic roles.
- `read_openfoam_file`: read reference field files for existing boundary condition types.
- `write_openfoam_file`: create the adapted field file.
- `reconcile_boundary_fields`: after writing all fields, use `apply_missing=true` to add any still-missing patches.
- `validate_case_static`: verify no missing-patch errors remain.

## Repair/Setup Plan Requirements

1. Inspect mesh boundary and infer patch roles.
2. For each field needed, retrieve the reference field content (if available) and map the old patch names to the new ones, assigning appropriate boundary condition types based on roles.
3. Write the new field file using `write_openfoam_file`.
4. After all fields are written, run `reconcile_boundary_fields` with `apply_missing=true`.
5. Run `validate_case_static` and fix any remaining boundary field inconsistencies.

## Validation Requirements

- After setup, `validate_case_static` must report no fatal errors related to missing or extra patches.
- The solver must start without unknown patch errors.

## Evidence And Limits

Derived from a successful setup of a compressible rhoSimpleFoam case (`2DCoflowJet`) with mesh patches: back, bottom, front, inlet, jet, jetwall, outlet, top. The reference case was `compressible/rhoSimpleFoam/gasMixing/injectorPipe`. This skill teaches the agent to adapt fields from a reference to a new mesh, but it does not prescribe the physical values; those must be taken from the user's problem description or the reference case with caution.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_adapt_initial_fields_from_reference_22238f-44a59c30`

## Purpose

Adapt initial field files (0/*) from a reference OpenFOAM case to a new mesh with different boundary patch names. The skill ensures that all required fields are present and that their boundary conditions are consistent with the mesh patches and the physics of the target case.

## Typical Symptoms

- The case is set up by copying a reference tutorial, but the mesh patches differ (e.g., inlet, outlet, wall vs. jet, jetwall, out).
- validate_case_static reports missing patches, extra patches, or patch type mismatches in 0/ field files.
- The solver may fail to start because of incomplete boundary definitions.

## Diagnostic Checklist

1. Inspect the mesh boundary with `inspect_mesh_boundary` to obtain the list of patch names and their types.
2. Run `infer_patch_roles` to assign semantic roles (inlet, outlet, wall, etc.) based on patch names and types.
3. For each required field (U, p, T, k, epsilon, nut, alphat, tracer0, etc.), inspect the reference 0.orig/ field file using `inspect_openfoam_dict` to capture the dimensions and internalField.
4. Determine appropriate boundary condition types for each mesh patch:
   - Wedge patches: type wedge;
   - Inlet patches: typically fixedValue for velocity, temperature, turbulent quantities; zeroGradient for pressure.
   - Outlet patches: inletOutlet or zeroGradient depending on field.
   - Wall patches: no-slip (fixedValue 0 for velocity), zeroGradient for pressure, wall functions for turbulence.
5. Construct the new boundaryField block with one entry per mesh patch, using the chosen types and sensible initial values. Inherit dimensions and internalField from the reference.
6. Write the new field file using `create_field_file` or `write_openfoam_file`.
7. After all fields are written, run `reconcile_boundary_fields` with `apply_missing=true` to add any missing patches and correct type mismatches.
8. Finally, run `validate_case_static` to confirm no fatal findings.

## Relevant Files

- 0/U, 0/p, 0/T, 0/k, 0/epsilon, 0/nut, 0/alphat, 0/tracer0 (and any additional fields required by the solver).
- constant/polyMesh/boundary
- system/controlDict (to verify application)

## Allowed Modification Scope

- Creating or overwriting 0/ field files.
- Editing boundaryField blocks within those files.
- Adding missing patches via `reconcile_boundary_fields`.

## Forbidden Actions

- Do not edit constant/polyMesh/*.
- Do not write arbitrary physical values; always derive from the reference case or user-provided data.
- Do not delete existing field files without understanding their purpose.

## MCP Tool Guidance

- `inspect_mesh_boundary`: returns patches and types.
- `infer_patch_roles`: adds semantic labels to patches.
- `inspect_openfoam_dict`: read dimensions and internalField from reference 0.orig/ files.
- `create_field_file`: construct a new field file with given dimensions, internalField, and boundaryField.
- `write_openfoam_file`: alternative if field file content is already generated.
- `reconcile_boundary_fields`: ensure all mesh patches are present in the boundaryField; add missing ones with `apply_missing=true`.
- `validate_case_static`: final check for static consistency.

## Repair/Setup Plan Requirements

1. Gather mesh patch names and types.
2. Infer patch roles.
3. For each field, inspect reference, choose BCs, build file, and write.
4. Reconcile all fields.
5. Validate.

## Validation Requirements

- After the adaptation, `validate_case_static` must pass with no fatal findings.
- Ensure no missing patches, no extra patches, and no type mismatches.

## Evidence And Limits

This skill is based on a successful setup of a compressible RANS jet case (rhoSimpleFoam) with wedge patches. The process of adapting fields from the injectorPipe tutorial to the ARN2 jet mesh (jet, jetwall, out, front, back) was used, but the specific boundary condition values (e.g., U=177 m/s, p=1e5 Pa, T=300 K) are case-specific and must be re-derived each time. The skill is limited to cases where a reference case with the same set of fields exists and the mesh is already present. It does not cover the creation of new fields or the selection of thermophysical models.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_rhosimplefoam_normalize_pressure_controls_02dd1f-04570aee`

## Purpose

Adapt a rhoSimpleFoam compressible OpenFOAM case to use modern pressure control and reference settings. Many older tutorial cases use legacy `rhoMin`/`rhoMax` entries in the SIMPLE dictionary, which can cause failures in OpenFOAM v2406 when the reference density cannot be evaluated. This skill guides the agent to replace those with dimensionless `pMinFactor`/`pMaxFactor` and to ensure that a pressure reference cell/point and value are defined.

## Typical Symptoms

- `fvsolution_pressure_control_legacy_density_limit` static validation finding.
- `fvsolution_pressure_reference_missing` finding.
- Solver fails with `--> FOAM FATAL ERROR: (reference density)` or similar messages.

## Diagnostic Checklist

1. Inspect `system/fvSolution` with `inspect_openfoam_dict`.
2. Check the `SIMPLE` sub-dictionary for the presence of `rhoMin` or `rhoMax` entries.
3. Check for missing `pRefCell` or `pRefPoint` and `pRefValue`.
4. If any of the above are true, the case needs normalization.

## Relevant Files

- `system/fvSolution`

## Allowed Modification Scope

- Replace the entire `SIMPLE` block with the correct entries using `patch_dictionary_block`.
- The new block must include:
  - `pMinFactor` and `pMaxFactor` (typically 0.5 and 1.5) instead of `rhoMin`/`rhoMax`.
  - `pRefCell` or `pRefPoint` (choose a cell in a region away from boundaries; e.g., `pRefCell 0` or `pRefPoint (0 0 0)`).
  - `pRefValue 0;`
- Preserve all other valid entries already present in the SIMPLE block (e.g., `nNonOrthogonalCorrectors`, `transonic`).

## Forbidden Actions

- Do not delete or modify the `solvers` or `relaxationFactors` sub-dictionaries unless they are also causing issues.
- Do not hardcode absolute pressure values unless the user provides them.

## MCP Tool Guidance

- Use `inspect_openfoam_dict` to examine the current `system/fvSolution`.
- Use `patch_dictionary_block` with `relative_path = "system/fvSolution"`, `block_name = "SIMPLE"`, and `block_body` containing the corrected entries.
- After the patch, run `validate_case_static` to confirm the fixes.

## Repair/Setup Plan Requirements

1. Read the current SIMPLE block.
2. Prepare a new block body that:
   - Removes `rhoMin` and `rhoMax`.
   - Adds `pMinFactor 0.5;` and `pMaxFactor 1.5;` (safe defaults).
   - Adds `pRefCell` or `pRefPoint` and `pRefValue`. If no cell index is known, use `pRefPoint (0 0 0)`. The agent should later confirm with the user or mesh.
3. Call `patch_dictionary_block`.
4. Validate with `validate_case_static`.

## Validation Requirements

- Static validation must pass with no `fvsolution_pressure_*` findings.
- The solver should start without density-related fatal errors.

## Evidence And Limits

- This skill is based on a successful trace where a rhoSimpleFoam case inherited from a gasMixer reference had `rhoMin 0.3` and `rhoMax 1.4` and no pressure reference. After normalization, the case passed static validation and ran to completion.
- The default `pMinFactor`/`pMaxFactor` values are safe for most subsonic/transonic flows; adjust if extreme pressure ratios are expected.
- The pressure reference point must be inside the domain; if the geometry is not centered at origin, the agent should ask the user for a suitable cell or point.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_adapt_boundary_fields_to_mesh_951871-50995131`

## Purpose

When initial field files are copied from a reference case, their boundaryField entries often contain patches that are not present in the target mesh. This skill guides the agent to reconcile and clean up the field files so that every patch in the boundaryField corresponds to a mesh patch, and no obsolete reference patches remain.

## Typical Symptoms

- validate_case_static reports 'boundary field missing patches' or 'extra patches' after copying fields.
- reconcile_boundary_fields reports missing patches (which it adds) and extra patches (which are left untouched).
- The agent sees patch names like inlet_air, inlet_fuel, or other reference-specific patches that are not in the mesh.

## Diagnostic Checklist

1. Inspect the mesh boundary with inspect_mesh_boundary and record the exact patch names.
2. Run reconcile_boundary_fields with apply_missing=true to add any missing patches.
3. After reconciliation, inspect each field file in 0/ using inspect_openfoam_dict.
4. For each field, compare the list of patches in boundaryField with the mesh patch names.
5. Identify any patches that are in the field but not in the mesh. These are obsolete reference patches.

## Relevant Files

- 0/U, 0/p, 0/T, 0/k, 0/epsilon, 0/nut, 0/alphat, 0/tracer0 (or any initial field files)
- constant/polyMesh/boundary

## Allowed Modification Scope

- Remove dictionary blocks corresponding to obsolete patches from each field's boundaryField using remove_dictionary_block.
- Do not add or modify patch types unless the user explicitly provides a mapping.

## Forbidden Actions

- Never delete a patch that exists in the mesh.
- Never edit constant/polyMesh files.
- Never change patch types arbitrarily; only remove the obsolete block.

## MCP Tool Guidance

- inspect_mesh_boundary: to get the authoritative list of mesh patches.
- inspect_openfoam_dict: to examine each field's boundaryField.
- reconcile_boundary_fields: run first with apply_missing=true to add missing patches.
- remove_dictionary_block: for each obsolete patch in each field, call with block_name like "boundaryField/inlet_air".
- validate_case_static: after all removals, confirm no findings remain.

## Repair/Setup Plan Requirements

1. Run inspect_mesh_boundary.
2. Run reconcile_boundary_fields with apply_missing=true.
3. For each field file in 0/, inspect its boundaryField.
4. For each patch name that is not in the mesh list, call remove_dictionary_block with that block_name.
5. Validate with validate_case_static.

## Validation Requirements

- validate_case_static must pass with no fatal boundary field findings.
- The number of patches in each field's boundaryField must equal the number of mesh patches.

## Evidence And Limits

- This pattern was observed in a successful rhoSimpleFoam case setup where the reference case compressible/rhoSimpleFoam/gasMixing/injectorPipe was adapted to a 2D coflowing jet mesh.
- The skill does not set patch types or values; it only removes patches that do not exist in the mesh.
- If the user needs to map physical values from obsolete patches to new patches, that must be done separately with patch_boundary_field.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_rhosimplefoam_fix_fvsolution_blocks_ab768c-33eec4e3`

## Purpose

Resolve fatal static validation errors in system/fvSolution that commonly occur when a rhoSimpleFoam case is set up from a reference template. The errors are:

- dictionary_macro_block_alias_regex_risk: relaxationFactors block aliases `$relaxationFactors-SIMPLE`, which contains quoted regex entries (e.g., `"(k|epsilon)"`) that may be expanded as invalid file-name paths.
- fvsolution_pressure_reference_missing: SIMPLE block lacks pRefCell (or pRefPoint) and pRefValue.
- fvsolution_pressure_control_legacy_density_limit: SIMPLE block uses legacy rhoMin/rhoMax instead of modern pMin/pMinFactor.

Replacing the relaxationFactors block with inline content and the SIMPLE block with the corrected entries eliminates these errors and allows the solver to run.

## Typical Symptoms

- validate_case_static returns fatal findings for system/fvSolution with the above error types.
- The case was constructed from a reference case that used the `relaxationFactors-SIMPLE` alias.
- The SIMPLE block contains `rhoMin` and `rhoMax` entries.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. If the findings include `dictionary_macro_block_alias_regex_risk` in `relaxationFactors`, inspect the current block with `inspect_openfoam_dict` for `system/fvSolution`.
3. If the findings include `fvsolution_pressure_reference_missing` or `fvsolution_pressure_control_legacy_density_limit`, inspect the `SIMPLE` block.
4. Confirm the solver is `rhoSimpleFoam` (check `system/controlDict` application entry).

## Relevant Files

- `system/fvSolution`

## Allowed Modification Scope

- Replace the entire `relaxationFactors` block with the inline version using `patch_dictionary_block`.
- Replace the `SIMPLE` block with the corrected version, preserving all other entries (e.g., `nNonOrthogonalCorrectors`, `transonic`).

## Forbidden Actions

- Do not remove the `relaxationFactors` block entirely; it is required for solver convergence.
- Do not delete the `SIMPLE` block; only patch the entries that cause the errors.

## MCP Tool Guidance

1. Use `validate_case_static` to detect the errors.
2. Use `inspect_openfoam_dict` to view the current `relaxationFactors` and `SIMPLE` blocks.
3. Use `patch_dictionary_block` to apply the corrections.

**Corrected relaxationFactors block (inline)**

```
fields
{
    p               0.3;
    rho             0.05;
}
equations
{
    U               0.7;
    "(k|epsilon)"   0.7;
    e               0.5;
    tracer0         1;
    ".*Final"       1.0;
}
```

**Corrected SIMPLE block**

```
nNonOrthogonalCorrectors 0;
pMinFactor      0.5;
pMaxFactor      1.5;
pRefCell        0;
pRefValue       1e5;
residualControl
{
    p               1e-4;
    U               1e-5;
    "(k|epsilon)"   1e-5;
}
```

If the SIMPLE block already contains other entries (e.g., `transonic false`), include them unchanged.

## Repair/Setup Plan Requirements

1. Run `validate_case_static`.
2. If the three error types are present, apply the two `patch_dictionary_block` calls.
3. Re-run `validate_case_static` to confirm the errors are resolved.

## Validation Requirements

- `validate_case_static` must no longer report `dictionary_macro_block_alias_regex_risk`, `fvsolution_pressure_reference_missing`, or `fvsolution_pressure_control_legacy_density_limit` for `system/fvSolution`.
- The solver should be able to start without fatal errors; the segment's successful `rhoSimpleFoam` run confirms the fix.

## Evidence And Limits

- The relaxation factor values (p 0.3, rho 0.05, U 0.7, etc.) are taken from the reference case `compressible/rhoSimpleFoam/gasMixing/injectorPipe` and worked for the ASJ jet case. They may be adjusted for other compressible flows but are generally safe defaults.
- The pressure reference values (pRefCell 0, pRefValue 1e5) assume atmospheric pressure; adjust pRefValue if the simulation operates at a different pressure level.
- The pMinFactor/pMaxFactor values (0.5/1.5) are typical; they can be tuned if pressure oscillations occur.
- This skill does not handle `constant/thermophysicalProperties` errors, which must be addressed separately.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_reconcile_initial_fields_to_mesh_6cf607-b4e633a8`

## Purpose

When a reference OpenFOAM case is copied to a new mesh, the 0/ field files retain the boundary patch names from the original mesh. This skill guides the agent to reconcile those patches with the current mesh, ensuring every field file contains all mesh patches with correct types (empty, symmetry, wall, patch, etc.).

## Typical Symptoms

- validate_case_static reports boundary_field_inconsistent or boundary_patch_type_mismatch.
- Field files have extra patches not in the mesh or miss patches present in the mesh.

## Diagnostic Checklist

1. Inspect the mesh boundary with inspect_mesh_boundary.
2. Infer semantic roles using infer_patch_roles (optional but helpful).
3. Use reconcile_boundary_fields with apply_missing=true and field_paths set to the field files that need fixing (e.g., ["0/alphat", "0/nut", "0/tracer0"]).
4. Run validate_case_static again to confirm resolution.

## Relevant Files

- constant/polyMesh/boundary
- 0/* (all initial field files)

## Allowed Modification Scope

- Only modify field boundaryField entries via reconcile_boundary_fields.

## Forbidden Actions

- Do not manually edit boundaryField patches; use reconcile_boundary_fields.
- Do not alter mesh files.

## MCP Tool Guidance

- inspect_mesh_boundary: returns current patch names and types.
- infer_patch_roles: suggests inlet/outlet/wall roles, but not needed for reconciliation.
- reconcile_boundary_fields: call with apply_missing=true and field_paths containing the paths of fields that failed validation.
- validate_case_static: verify after reconciliation.

## Repair/Setup Plan Requirements

- The agent must first validate the case to see which fields are inconsistent.
- Then call reconcile_boundary_fields on those fields.

## Validation Requirements

- No boundary_field_inconsistent or boundary_patch_type_mismatch findings in validate_case_static.

## Evidence And Limits

- Evidence: The trace shows that reconcile_boundary_fields successfully added missing patches and corrected types for 0/alphat, 0/nut, and 0/tracer0, leading to a clean validate_case_static.
- Limits: This skill does not set field values; it only ensures patch coverage. Patch-specific values (e.g., fixedValue for inlets) must be set separately using write_openfoam_file or patch_boundary_field.
