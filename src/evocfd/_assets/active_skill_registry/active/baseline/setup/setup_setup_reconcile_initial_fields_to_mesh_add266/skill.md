## Purpose
This skill ensures that initial field files (0/U, 0/p, 0/k, 0/epsilon, 0/nut) have boundary patches covering all patches in the mesh after constructing a case from a reference. It uses the reconcile_boundary_fields tool to add missing patches with appropriate boundary types inferred from the mesh and the reference field templates.

## Typical Symptoms
- Static validation warns about missing patches in field files
- OpenFOAM solver fails with "Cannot find patchField entry for patch X in field Y"
- After copying reference field files, the boundary patches do not match the current mesh

## Diagnostic Checklist
1. Verify mesh exists: inspect constant/polyMesh/boundary.
2. Verify field files exist: 0/U, 0/p, 0/k, 0/epsilon, 0/nut.
3. Run reconcile_boundary_fields with apply_missing=false to preview missing patches.
4. If missing patches are found, proceed with apply_missing=true.

## Relevant Files
0/U, 0/p, 0/k, 0/epsilon, 0/nut, constant/polyMesh/boundary

## Allowed Modification Scope
- Add missing patches to boundaryField of each field file via reconcile_boundary_fields
- Do not modify existing patches unless they are type-mismatched or invalid

## Forbidden Actions
- Do not edit mesh files
- Do not delete existing boundary patches unless they are clearly invalid and not present in the mesh

## MCP Tool Guidance
- Use inspect_mesh_boundary to get the list of mesh patches.
- Use reconcile_boundary_fields with apply_missing=true to automatically add missing patches. The tool will infer appropriate boundary types based on the mesh patch types and the existing field template.
- After reconciliation, run validate_case_static to confirm no missing patch errors remain.

## Repair/Setup Plan Requirements
The setup agent should:
1. If the case was constructed from a reference and includes initial field files, suspect boundary mismatch.
2. Call reconcile_boundary_fields with apply_missing=true.
3. Validate the case with validate_case_static.
4. If any field files still have missing patches, manually use patch_boundary_field to add the missing patch with appropriate type.

## Validation Requirements
- validate_case_static must report no missing patch findings
- The case must be ready for solver execution with all field files covering the mesh boundary

## Evidence And Limits
This skill is derived from a successful setup of a NASA wall-mounted hump case using simpleFoam with a mesh and reference field files from simpleCar. The reconcile_boundary_fields tool successfully added missing patches for bottom, front, back, inlet, outlet, and top. The skill is applicable to any OpenFOAM case where field files are copied from a reference and need boundary reconciliation. Note that the tool may assign standard boundary types (e.g., zeroGradient for walls) which may need adjustment based on the user's requirements.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_initial_rans_fields_simplefoam_84e53c-ae7844e9`

## Purpose

For a simpleFoam RANS kOmegaSST external aerodynamics case (2D), this skill provides guidance on writing the initial field files (U, p, k, omega, nut) with concrete boundary conditions derived from the mesh. It ensures that every mesh patch has a valid boundary condition entry in each field file, avoiding common errors such as missing patches or incorrect type choices.

## Typical Symptoms

- The case has a mesh but no 0/ field files, or the existing files use placeholder variables.
- The mesh includes wall, inlet, outlet, and empty patches.
- The solver is simpleFoam, and the turbulence model is kOmegaSST.
- The user intends to run a steady incompressible RANS simulation.

## Diagnostic Checklist

1. Inspect the mesh with `inspect_mesh_boundary` to list patch names and types.
2. Use `infer_patch_roles` to get semantic roles (wall, inlet, outlet, empty).
3. Check the current case directory with `inspect_case` to see if any 0/ files already exist.

## Relevant Files

- `0/U` – velocity field (volVectorField).
- `0/p` – pressure field (volScalarField).
- `0/k` – turbulent kinetic energy (volScalarField).
- `0/omega` – specific dissipation rate (volScalarField).
- `0/nut` – turbulent viscosity (volScalarField).

## Allowed Modification Scope

You may create or overwrite the files listed above. Boundary conditions must be assigned for every patch in the mesh. The internal field values should be sensible defaults (e.g., U = freestream velocity, p = 0, k = 1e-3, omega = 1e-3, nut = 0) but the user must be warned that these may need adjustment for the actual Reynolds number.

## Forbidden Actions

- Do not alter mesh files.
- Do not delete existing field files unless the user confirms.
- Do not use OpenFOAM variable substitutions (e.g., `$turbulentKE`); always write concrete numbers.

## MCP Tool Guidance

- `inspect_mesh_boundary`: Get patch names and types.
- `infer_patch_roles`: Map patch names to semantic roles.
- `validate_openfoam_file_content`: Use to pre-check the field content before writing.
- `write_openfoam_file`: Write the field file with the correct FoamFile header, dimensions, internalField, and boundaryField.
- `reconcile_boundary_fields`: Run with `apply_missing=true` to add any missing patches to the field files.
- `sort_poly_mesh_boundary_by_start_face`: Ensure consistent patch ordering.
- `validate_case_static`: Final static check.

## Repair/Setup Plan Requirements

The agent must follow this sequence:

1. Inspect mesh and infer patch roles.
2. For each field (U, p, k, omega, nut), construct a field file with:
   - FoamFile header with correct class.
   - Dimensions.
   - Internal field with a placeholder value (see below).
   - Boundary field entries for every mesh patch, using the following template:
     - **wing (wall)**: U: `noSlip`; p: `zeroGradient`; k: `kqRWallFunction` with value equal to internal field; omega: `omegaWallFunction` with value equal to internal field; nut: `nutkWallFunction` with value `uniform 0`.
     - **inlet (patch)**: U: `fixedValue` with internal field value; p: `zeroGradient`; k: `fixedValue` with internal field value; omega: `fixedValue` with internal field value; nut: `calculated` with value `uniform 0`.
     - **outlet (patch)**: U: `inletOutlet` with `inletValue uniform (0 0 0)` and `value` equal to internal field; p: `fixedValue` with internal field value (usually 0); k: `inletOutlet` with `inletValue` and `value` equal to internal field; omega: `inletOutlet` with `inletValue` and `value` equal to internal field; nut: `calculated` with value `uniform 0`.
     - **front/back (empty)**: `type empty` for all fields.
3. Use `validate_openfoam_file_content` to check each field file before writing.
4. Write each field file with `write_openfoam_file`.
5. Run `reconcile_boundary_fields` with `apply_missing=true`.
6. Run `sort_poly_mesh_boundary_by_start_face`.
7. Run `validate_case_static`.

## Validation Requirements

- `validate_case_static` must pass without errors.
- `reconcile_boundary_fields` reports no missing patches for the active field files.
- The solver starts and runs without immediate FPE or boundary condition errors.

## Evidence And Limits

This skill is based on a successful setup for a NACA0012 airfoil case with simpleFoam and kOmegaSST. The internal field values (U=10 m/s, k=0.001, omega=0.001, nut=0, p=0) are placeholders. For a different Reynolds number or geometry, the user must update the internal field values (especially U, k, and omega) and the kinematic viscosity in constant/transportProperties. The skill does not guarantee convergence; it only provides a valid starting configuration.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_initial_fields_mesh_patch__f9b967-0956fef7`

## Purpose

This skill guides the agent through setting up the initial field files (`0/U`, `0/p`, `0/k`, `0/omega`, `0/nut`) for a steady incompressible RANS simulation using `simpleFoam`. The core challenge is that the user's boundary requirements may use patch names (e.g., "airfoil") that do not match the actual mesh patch names (e.g., "wing"). The skill provides a reusable workflow to inspect the mesh, map the user's intended boundary types to the correct mesh patches, and write field files with the proper patch names and standard boundary conditions.

## Typical Symptoms

- The user provides boundary requirements with patch names that differ from the mesh.
- The solver fails with "missing patch" or "patch not found in mesh" errors.
- Field files are missing, contain unresolved variable placeholders, or reference incorrect patch names.

## Diagnostic Checklist

1. Use `inspect_case` to confirm the case structure and that system/constant files are present.
2. Use `inspect_mesh_boundary` to list all mesh patches and their types.
3. Use `infer_patch_roles` to obtain a semantic mapping (inlet, outlet, wall, empty) for each patch.
4. Compare the user's boundary requirements with the inferred roles and actual patch names.
5. Check existing `0/` field files (if any) for missing or extra patches using `validate_openfoam_file_content`.

## Relevant Files

- `0/U` (velocity)
- `0/p` (pressure)
- `0/k` (turbulent kinetic energy)
- `0/omega` (specific dissipation rate)
- `0/nut` (turbulent viscosity)

## Allowed Modification Scope

- Writing new field files via `write_openfoam_file`.
- Using `reconcile_boundary_fields` to add missing patches and remove extra patches.
- Running `validate_case_static` after modifications.

## Forbidden Actions

- Do not edit mesh files in `constant/polyMesh`.
- Do not write hardcoded physical values (e.g., velocity 10 m/s, k=0.1) without informing the user that these are placeholders and must be adjusted.

## MCP Tool Guidance

- `inspect_mesh_boundary`: always call first to get the authoritative list of patch names.
- `infer_patch_roles`: use to assign roles like inlet, outlet, wall, empty.
- `validate_openfoam_file_content`: check proposed file content before writing; pay attention to missing/extra patch findings.
- `write_openfoam_file`: write the field file with a concrete internalField and boundaryField that uses the actual mesh patch names.
- `reconcile_boundary_fields`: run with `apply_missing=true` after all fields are written to ensure every field covers every mesh patch.
- `validate_case_static`: run as a final sanity check.

## Repair/Setup Plan Requirements

1. Map the user's boundary requirements to the actual mesh patches using the inferred roles.
   - For each user requirement (e.g., "airfoil" -> wall), find the mesh patch with the role "wall" (e.g., "wing").
   - If a role is ambiguous, flag it and ask the user.
2. For each field, construct the file content with the correct patch names and standard boundary conditions:
   - **U**: wall -> `noSlip`; inlet -> `fixedValue` with a placeholder velocity; outlet -> `inletOutlet` with `inletValue uniform (0 0 0)`; empty -> `empty`.
   - **p**: wall -> `zeroGradient`; inlet -> `zeroGradient`; outlet -> `fixedValue` with placeholder 0; empty -> `empty`.
   - **k**: wall -> `kqRWallFunction`; inlet -> `fixedValue` with placeholder; outlet -> `inletOutlet`; empty -> `empty`.
   - **omega**: wall -> `omegaWallFunction`; inlet -> `fixedValue` with placeholder; outlet -> `inletOutlet`; empty -> `empty`.
   - **nut**: wall -> `nutkWallFunction`; other patches -> `calculated` or `inletOutlet` as appropriate; empty -> `empty`.
3. Use placeholder values (e.g., `uniform (10 0 0)` for U, `uniform 0` for p, `uniform 0.1` for k, `uniform 10` for omega, `uniform 0` for nut) and clearly warn the user that these must be verified.
4. After writing all fields, run `reconcile_boundary_fields` and `validate_case_static`.

## Validation Requirements

- `reconcile_boundary_fields` must report no missing patches for any field.
- `validate_case_static` must pass without fatal errors.
- The solver must start without patch-related fatal errors.

## Evidence And Limits

This skill is based on a successful setup of the 2DANW airfoil case where the mesh had patches `back`, `front`, `inlet`, `outlet`, `wing` and the user's requirements specified `airfoil` as the wall. The agent mapped `airfoil` to `wing` and wrote the field files accordingly. The skill is limited to incompressible steady RANS `simpleFoam` cases with external aerodynamics-like boundary conditions. It does not prescribe actual flow quantities; the user must provide them. The skill is guidance-only and does not replay specific file writes.

## Merged Candidate Evidence

Source proposal: `proposal-setup_repair_reconcile_nut_boundary_empty_patches_fd6fc7-63ddbaf6`

## Purpose

Fix the boundary field type mismatch for the nut field when the mesh contains empty patches (e.g., front and back in a 2D case) and the nut field boundaryField incorrectly uses 'calculated' type instead of 'empty'.

## Typical Symptoms

- `validate_case_static` reports `boundary_patch_type_mismatch` for `0/nut`:
  - `mesh patch back has type empty, but field patch (front|back|...) uses type calculated; expected empty`
  - `mesh patch front has type empty, but field patch (front|back|...) uses type calculated; expected empty`
- The solver may crash or produce incorrect turbulence viscosity near empty patches.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. Look for `boundary_patch_type_mismatch` findings on `0/nut`.
3. Confirm that the mesh has empty patches (e.g., `front`, `back`).
4. Ensure the field is `nut` and no other fields have similar mismatches that require a different fix.

## Relevant Files

- `0/nut` – the scalar turbulence viscosity field.
- `constant/polyMesh/boundary` – mesh boundary definition (do not edit).

## Allowed Modification Scope

Only the `0/nut` file may be modified using the `reconcile_boundary_fields` tool. The tool will:
- Set `type empty;` for patches that are empty in the mesh.
- Set `type zeroGradient;` for inlet/outlet patches (if they were `calculated` and the mesh type is `patch`).
No manual editing of field values or other boundaries is permitted.

## Forbidden Actions

- Do not edit mesh files.
- Do not remove or rename the nut file.
- Do not manually adjust patch types or values; use the reconciliation tool.

## MCP Tool Guidance

- `reconcile_boundary_fields` with `apply_missing=true` will automatically add missing patches and fix type mismatches. It is safe and idempotent.
- `validate_case_static` must be run after the reconciliation to confirm the fix.

## Repair/Setup Plan Requirements

This skill is a macro tool plan. Execute the tools in order:
1. `reconcile_boundary_fields` targeting `0/nut` only.
2. `validate_case_static`.

If the second step returns no findings, the repair is successful.

## Validation Requirements

- `validate_case_static` must return an empty findings list.
- No new errors should appear.

## Evidence And Limits

- **Evidence**: This skill was derived from a setup trace where the nut field initially had `calculated` type for empty patches. The reconciliation tool changed front/back to `empty` and inlet/outlet to `zeroGradient`, and the static validation passed.
- **Limits**: This skill only applies to `0/nut` and only when the mismatch involves empty patches. It does not fix missing patches that require user-provided values or other boundary types. For other fields or mesh configurations, use a different boundary reconciliation skill.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_remove_unneeded_fvoptions_blocks_1ad986-bef7a7c3`

## Purpose

Clean up the system/fvOptions file by removing dictionary blocks that are not required by the current physics intent. This prevents unnecessary source terms, porosity models, or MRF zones from causing confusion or runtime errors when a case is set up from a reference case that includes extra physical models.

## Typical Symptoms

- The fvOptions file contains a block such as `porosity1` but the user intent does not mention porous flow, MRF, or scalar sources.
- The reference case had a porosity or MRF zone that is not appropriate for the new case (e.g., external aerodynamics with no porous media).
- The block may not cause an immediate error, but it can interfere with solver convergence or produce unexpected results.

## Diagnostic Checklist

1. Inspect the fvOptions file using `inspect_openfoam_dict` or `read_openfoam_file`.
2. For each block, identify its type (e.g., `porosity`, `MRF`, `scalarCodedSource`).
3. Compare the block type against the physics_tags provided by the user (e.g., `incompressible`, `turbulent`, `external_flow`, `steady`, `rans`).
4. If the block type is not required by the physics, mark it for removal.
5. Confirm that no other dictionaries or function objects reference the block.

## Relevant Files

- `system/fvOptions` – the main file to inspect and modify.

## Allowed Modification Scope

- Remove individual dictionary blocks that are clearly irrelevant to the physics.
- Do not modify other parts of the fvOptions file.

## Forbidden Actions

- Do not remove the entire fvOptions file.
- Do not remove blocks that are required by the solver or other physics models.
- Do not remove blocks without checking the user intent.

## MCP Tool Guidance

- Use `inspect_openfoam_dict` or `read_openfoam_file` to list all blocks in system/fvOptions.
- Use `remove_dictionary_block` to delete a specific block, e.g., `remove_dictionary_block(case_path, "system/fvOptions", "porosity1")`.
- After removal, use `validate_case_static` to ensure no errors.

## Repair/Setup Plan Requirements

1. Inspect the fvOptions file.
2. If a block is not needed, remove it.
3. Validate the case.

## Validation Requirements

- `validate_case_static` must pass after removal.
- If the fvOptions file becomes empty, it is acceptable to leave it as an empty dictionary.

## Evidence And Limits

- Evidence: In the NASA wall-mounted hump setup, a porosity1 block inherited from the simpleCar reference case was removed because the physics did not require porous flow. The case later ran successfully.
- Limits: This skill does not handle cases where the fvOptions file contains blocks that are partially relevant or where the user intent is ambiguous. In such cases, the agent should skip or ask the user.

## Merged Candidate Evidence

Source proposal: `proposal-setup_patch_boundary_field_no_outer_braces_1e72d9-0d67dd45`

## Purpose

When modifying a boundary patch in an OpenFOAM field file using the `patch_boundary_field` tool, the `patch_body` argument must contain only the dictionary entries (e.g., `type`, `value`) without the outer braces `{}`. Including the outer braces will cause the tool to insert an anonymous nested block, leading to the errors `dictionary_anonymous_nested_block` and `boundary_field_anonymous_nested_patch_body`.

## Typical Symptoms

- `patch_boundary_field` fails with a fatal finding: `dictionary_anonymous_nested_block`
- The error message points to a line where an open brace `{` appears without a preceding keyword
- The `boundary_field_anonymous_nested_patch_body` finding indicates that the patch body started with an anonymous nested dictionary

## Diagnostic Checklist

- If a `patch_boundary_field` call fails, inspect the `patch_body` string for leading `{`
- Verify that the `patch_body` contains only the required entries, not a block delimited by braces
- Use `validate_case_static` after any boundary field modification to detect structural issues

## Relevant Files

- Any 0/ field file that requires boundary patching: `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut`, etc.

## Allowed Modification Scope

- Provide `patch_body` as a string of key-value entries, separated by semicolons, with proper indentation, but without outer braces
- For example: `"type            fixedValue;\nvalue           uniform (0 0 0);"`

## Forbidden Actions

- Do not supply `patch_body` starting with `{` and ending with `}`. The tool will already wrap the entries in the required dictionary braces.

## MCP Tool Guidance

- Use `patch_boundary_field` with `patch_body` as described above
- Always follow with `validate_case_static`

## Repair/Setup Plan Requirements

- When a boundary patch needs to be overridden, ensure the `patch_body` does not contain outer braces
- If the error `dictionary_anonymous_nested_block` is encountered, re-issue the `patch_boundary_field` call with the corrected `patch_body` (no outer braces)

## Validation Requirements

- Run `validate_case_static` after every `patch_boundary_field` call
- If validation fails with `dictionary_anonymous_nested_block`, correct the `patch_body` and retry

## Evidence And Limits

- This skill is derived from an observed failure where the agent provided `"{\n    type            fixedValue;\n    value           uniform (0 0 0);\n}"`
- The correct form is `"    type            fixedValue;\n    value           uniform (0 0 0);"`
- The skill applies to all field files and boundary patches whenever `patch_boundary_field` is used.

## Merged Candidate Evidence

Source proposal: `proposal-setup_simplefoam_airfoil_initial_fields_97e94d-c3311518`

## Purpose
Set up initial field files for a steady incompressible turbulent RANS simpleFoam case on a 2D airfoil mesh with standard boundary patches: wing (wall), inlet (freestream), outlet (pressure outlet), front/back (empty). The skill uses user-provided freestream velocity magnitude and kinematic viscosity to define the inlet velocity and set transport properties. Turbulence fields (k, omega, nut) are initialized with low-turbulence freestream values and wall functions on the wing.

## Typical Symptoms
- The case is newly created from a reference with 0/U, 0/p, etc., but the boundary conditions need to be adapted to the actual mesh patches.
- The user provides a mesh with specific boundary names and desires a validated setup.

## Diagnostic Checklist
1. Run `inspect_case` to confirm case structure.
2. Run `inspect_mesh_boundary` to list patches and confirm wing, inlet, outlet, front, back exist with correct types.
3. Verify `constant/transportProperties` has `nu` entry; if not, set it using `patch_dictionary_entry` with the user-supplied kinematic viscosity.
4. Verify `constant/turbulenceProperties` has `RASModel kOmegaSST`.
5. Read `system/controlDict` and ensure application is `simpleFoam`.

## Relevant Files
- `system/controlDict` (application)
- `constant/transportProperties` (nu)
- `constant/turbulenceProperties` (RASModel)
- `0/U`, `0/p`, `0/k`, `0/omega`, `0/nut` (initial fields)

## Allowed Modification Scope
- Write field files using `create_field_file` or `write_openfoam_file`, then `reconcile_boundary_fields`.
- Use `patch_dictionary_entry` to set `nu` in `transportProperties`.
- Do not modify mesh files.

## Forbidden Actions
- Do not change the solver application in `controlDict`.
- Do not remove or alter the mesh boundary.
- Do not set wall boundary conditions on `k`, `omega`, `nut` that override wall functions; use standard wall function types (`kqRWallFunction`, `omegaWallFunction`, `nutkWallFunction` or `zeroGradient` for `nut`).

## MCP Tool Guidance
- Use `create_field_file` to create each field with dimensions, internalField, and boundaryField. For `U`:
  - dimensions `[0 1 -1 0 0 0 0]`
  - internalField `uniform (Umag 0 0)` where `Umag` is user-provided freestream magnitude.
  - boundaryField:
    - `inlet`: type `fixedValue`; value `uniform (Umag 0 0)`
    - `wing`: type `noSlip`;
    - `outlet`: type `zeroGradient`; (or `pressureInletOutletVelocity` if backflow expected)
    - `front`/`back`: type `empty`;
- For `p`:
  - dimensions `[0 2 -2 0 0 0 0]`
  - internalField `uniform 0`
  - boundaryField:
    - `inlet`: type `zeroGradient`;
    - `wing`: type `zeroGradient`;
    - `outlet`: type `fixedValue`; value `uniform 0`;
    - `front`/`back`: type `empty`;
- For `k`:
  - dimensions `[0 2 -2 0 0 0 0]`
  - internalField `uniform 1e-08` (or user-provided)
  - boundaryField:
    - `inlet`: type `fixedValue`; value `$internalField`;
    - `wing`: type `kqRWallFunction`; value `$internalField`;
    - `outlet`: type `zeroGradient`;
    - `front`/`back`: type `empty`;
- For `omega`:
  - dimensions `[0 0 -1 0 0 0 0]`
  - internalField `uniform 1e-04` (or estimated from turbulence intensity and length scale)
  - boundaryField:
    - `inlet`: type `fixedValue`; value `$internalField`;
    - `wing`: type `omegaWallFunction`; value `$internalField`;
    - `outlet`: type `zeroGradient`;
    - `front`/`back`: type `empty`;
- For `nut`:
  - dimensions `[0 2 -1 0 0 0 0]`
  - internalField `uniform 0`
  - boundaryField:
    - `inlet`: type `calculated`; value `uniform 0`;
    - `wing`: type `nutkWallFunction`; value `uniform 0`;
    - `outlet`: type `calculated`; value `uniform 0`;
    - `front`/`back`: type `empty`;
- After writing all fields, run `reconcile_boundary_fields` with `apply_missing=true` to ensure patch coverage.
- Finally, run `validate_case_static` to confirm no static errors.

## Repair/Setup Plan Requirements
- The agent must have the user-provided freestream velocity magnitude and kinematic viscosity. If not given, ask.
- The agent must confirm the mesh boundary patches match the expected names.

## Validation Requirements
- After setup, run simpleFoam and check for solver completion without floating-point exceptions or NaN. The trace shows success.

## Evidence And Limits
- **Evidence**: This guidance was successfully used in the NACA0012 RANS setup with Re=6M, U=1 m/s, nu=1.6667e-7, and the solver completed without errors.
- **Limits**: The physical values for `k` and `omega` are based on low-turbulence external aerodynamics assumptions; the user may need to adjust them based on actual turbulence intensity. The outlet `U` condition assumes no backflow; if backflow is expected, use `pressureInletOutletVelocity`. The wall functions are appropriate for high-Re mesh with y+ in the log-law region.
