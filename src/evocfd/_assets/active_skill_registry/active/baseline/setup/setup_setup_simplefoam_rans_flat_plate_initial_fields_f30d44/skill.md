## Purpose
To set up initial field files (U, p, k, epsilon, nut) for a steady incompressible RANS flat plate case using simpleFoam, adapting boundary conditions to the given mesh and user boundary requirements, and using reference field values as defaults.

## Typical Symptoms
When creating a new case from a reference, the 0/ directory may contain field files with patch names that do not match the current mesh, or missing patches. The solver may fail with missing boundary conditions.

## Diagnostic Checklist
1. Inspect case to see which 0/ files exist.
2. Inspect mesh boundary to list patch names and types.
3. Infer patch roles to identify inlet, outlet, wall, symmetry, empty.
4. Compare user boundary requirements with patches.

## Relevant Files
- 0/U
- 0/p
- 0/k
- 0/epsilon
- 0/nut
- constant/polyMesh/boundary

## Allowed Modification Scope
The agent may write or overwrite 0/U, 0/p, 0/k, 0/epsilon, 0/nut. It may use reconcile_boundary_fields to add missing patch entries. Do not change system/controlDict, fvSchemes, fvSolution unless necessary.

## Forbidden Actions
- Do not modify mesh files.
- Do not remove function objects or fvOptions as part of this skill; that is a separate repair.

## MCP Tool Guidance
- `inspect_case`: Check case structure and existing 0/ files.
- `inspect_mesh_boundary`: Retrieve patch names and types.
- `infer_patch_roles`: Map patch names to semantic roles.
- `write_openfoam_file`: Write new field files with appropriate boundary conditions. Use the following boundary condition templates:
  * U: inlet fixedValue, outlet pressureInletOutletVelocity, wall noSlip, symmetry symmetry, empty empty.
  * p: outlet fixedValue uniform 0, inlet zeroGradient, wall zeroGradient, symmetry symmetry, empty empty.
  * k: inlet fixedValue, outlet zeroGradient, wall kqRWallFunction, symmetry symmetry, empty empty.
  * epsilon: inlet fixedValue, outlet zeroGradient, wall epsilonWallFunction, symmetry symmetry, empty empty.
  * nut: inlet calculated, outlet calculated, wall nutkWallFunction, symmetry symmetry, empty empty.
- `reconcile_boundary_fields`: After writing all field files, run with apply_missing=true to add any extra mesh patches (e.g., bottom, center) with appropriate types (e.g., zeroGradient for scalar fields, noSlip for U, etc.).
- `validate_case_static`: Verify no fatal errors like missing cell zones or dictionary issues.

## Setup/Repair Plan Requirements
1. Inspect mesh and get user boundary requirements.
2. If the user hasn't provided specific field values, use reference case values (e.g., U=10 m/s, k=0.375, epsilon=0.125, nut=0, p=0).
3. Write each field file with the correct boundary conditions for each patch.
4. Run reconcile_boundary_fields to cover any extra mesh patches.
5. Validate the case.

## Validation Requirements
After setup, the case should pass static validation and the solver should start without missing boundary condition errors. The first solver run may still fail due to function objects or fvOptions, which are handled by separate repair skills.

## Evidence And Limits
This skill is based on a successful setup of a flat plate ZPG case using the simpleCar reference. The field values are taken from the reference and may not match the user's specified Reynolds number; the user should adjust U and turbulence quantities accordingly. The boundary condition templates are appropriate for a flat plate with pressure outlet and symmetry top. The skill does not create fvSchemes, fvSolution, or controlDict; those are assumed to be provided by reference inheritance.

## Repair/Setup Plan Requirements
Not explicitly provided by the Skill Evolution Agent; use the structured policy, retrieval keys, tool plan, and source trace evidence before applying this candidate.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_initial_fields_2d_guidance_6b7326-024a8c36`

## Purpose

This skill guides the agent through the creation of initial field files (U, p, k, omega, nut) for a steady, incompressible, turbulent RANS simulation using simpleFoam. The mesh must contain at least one wall, one inlet, one outlet, and two empty patches (typical of 2D external aerodynamics). The skill ensures that every patch is explicitly covered by the boundary conditions and that the field files are statically valid before the solver is launched.

## Typical Symptoms

- The case has system/controlDict, constant/transportProperties, and constant/turbulenceProperties, but the `0/` directory is missing or contains field files with include directives that cannot be resolved.
- The user has provided a mesh with patches named (or mapped to) `wing`, `inlet`, `outlet`, `front`, `back`.
- The workflow requests a setup skill for a `simpleFoam` case with `incompressible`, `turbulent`, `steady`, `rans`, `external_flow` tags.

## Diagnostic Checklist

1. Run `inspect_case` to confirm the case structure and presence of `constant/polyMesh`.
2. Run `inspect_mesh_boundary` to list all patch names and types.
3. Run `infer_patch_roles` to obtain semantic roles for each patch.
4. Verify that the mesh contains at least one patch of type `wall`, one of type `patch` (inlet), one of type `patch` (outlet), and two of type `empty`.
5. Obtain the desired flow conditions from the user (freestream velocity, pressure, turbulence intensity). If not provided, use defaults (e.g., U = (10 0 0) m/s, p = 0, k = 0.1, omega = 1) and warn the user.

## Relevant Files

- `0/U` (volVectorField)
- `0/p` (volScalarField)
- `0/k` (volScalarField)
- `0/omega` (volScalarField)
- `0/nut` (volScalarField)
- `constant/polyMesh/boundary` (read only)

## Allowed Modification Scope

- Write new field files with `write_openfoam_file` (or `create_field_file` followed by `patch_boundary_field`).
- Use `reconcile_boundary_fields` with `apply_missing=true` to ensure every mesh patch appears in the `boundaryField` of each field file.
- Use `patch_dictionary_entry` to set `system/controlDict/application` if it is missing or incorrect.

## Forbidden Actions

- Do not edit `constant/polyMesh/*` files.
- Do not delete existing field files without a backup.
- Do not assume a specific turbulence model (e.g., kOmegaSST) unless the user specifies it; the skill is compatible with any RANS model that uses k, omega, and nut.

## MCP Tool Guidance

- `inspect_mesh_boundary` and `infer_patch_roles` are mandatory before any file writing.
- `write_openfoam_file` is the preferred tool for creating the five field files. Provide the full content, including the correct `FoamFile` header, dimensions, `internalField`, and `boundaryField`.
- `reconcile_boundary_fields` should be called after all files are written to catch any missing patches.
- `validate_case_static` must be the final step.

## Repair/Setup Plan Requirements

1. Inspect the case and mesh, infer roles.
2. For each field file, write a self-contained file with:
   - `dimensions` matching the standard OpenFOAM convention (U: [0 1 -1 0 0 0 0], p: [0 2 -2 0 0 0 0], k: [0 2 -2 0 0 0 0], omega: [0 0 -1 0 0 0 0], nut: [0 2 -1 0 0 0 0]).
   - `internalField` set to the user-supplied or default freestream values.
   - `boundaryField` blocks:
     - **inlet**: `U` fixedValue, `p` zeroGradient, `k` fixedValue, `omega` fixedValue, `nut` calculated.
     - **outlet**: `U` inletOutlet (inletValue uniform (0 0 0)), `p` fixedValue (uniform 0), `k` inletOutlet, `omega` inletOutlet, `nut` calculated.
     - **wall** (e.g., wing): `U` noSlip, `p` zeroGradient, `k` kqRWallFunction, `omega` omegaWallFunction, `nut` nutkWallFunction.
     - **empty** (front and back): `U`, `p`, `k`, `omega`, `nut` set to `empty`.
3. After writing all files, run `reconcile_boundary_fields` with `apply_missing=true`.
4. Run `validate_case_static` and resolve any findings.

## Validation Requirements

- `validate_case_static` must return an empty findings list.
- No warnings about missing boundary conditions or field file inconsistencies.

## Evidence And Limits

- This skill is derived from a successful setup of a 2D airfoil near-wake case (2DANW) where the mesh patches were `back` (empty), `front` (empty), `inlet` (patch), `outlet` (patch), `wing` (wall). The written fields led to a successful simpleFoam run with no solver errors.
- The skill is a guidance macro; it does not hardcode any physical values. The default values (U=10, p=0, k=0.1, omega=1) are placeholders that must be adjusted to the actual flow problem.
- The skill is only applicable when the mesh has exactly the five patch types (wall, inlet, outlet, empty, empty). If the mesh contains additional patches (e.g., symmetry, cyclic), the skill must be adapted or supplemented.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_initial_fields_simplefoam_ras_2d4d7e-5521019f`

## Purpose
Generate initial 0/ field files (U, p, k, epsilon, nut) for a simpleFoam incompressible steady RAS case. The skill guides the agent to inspect the mesh, infer patch roles, and write field files with standard boundary condition types that match the mesh and user requirements.

## Typical Symptoms
- Missing or incomplete 0/ field files after case construction.
- Field files contain patches from a reference case that do not exist in the current mesh.
- Solver fails with boundary condition errors due to missing patches.

## Diagnostic Checklist
1. Use `inspect_mesh_boundary` to list all mesh patches, their types, and names.
2. Use `infer_patch_roles` to map each patch to a semantic role (inlet, outlet, wall, symmetry, empty, etc.).
3. Compare the current 0/ field files (if any) using `read_openfoam_file` to see if they cover all mesh patches.
4. Check the user's boundary requirements. If not provided, rely on inferred roles.

## Relevant Files
- `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut` (to be created or overwritten)
- `constant/polyMesh/boundary` (read via inspect_mesh_boundary)
- `system/controlDict` (for application name, but not modified by this skill)

## Allowed Modification Scope
- Create new 0/ field files with correct dimensions, internalField, and boundaryField.
- Overwrite existing 0/ field files only if they are mismatched with the mesh or user intent.
- Use `reconcile_boundary_fields` to add missing patches after creation.

## Forbidden Actions
- Do not modify mesh files.
- Do not change physical constants (transportProperties, turbulenceProperties) unless explicitly required by the user.
- Do not create fields for solvers other than simpleFoam RANS.
- Do not hardcode numeric values (e.g., inlet velocity, k, epsilon) without evidence from user intent or reference case.

## MCP Tool Guidance
- Use `inspect_mesh_boundary` to get the list of patches.
- Use `infer_patch_roles` to get semantic roles.
- For each field (U, p, k, epsilon, nut), use `create_field_file` with:
  - `field_name` matching the object name
  - `foam_class` appropriate (volScalarField for p, k, epsilon, nut; volVectorField for U)
  - `dimensions` from standard OpenFOAM (e.g., [0 2 -2 0 0 0 0] for p/k, [0 2 -3 0 0 0 0] for epsilon, [0 2 -1 0 0 0 0] for nut, [0 1 -1 0 0 0 0] for U)
  - `internal_field` from user or reference (e.g., uniform 0 for p/nut, uniform (10 0 0) for U, etc.)
  - `boundary_field` as a dictionary mapping patch names to {type, value} blocks. Use the following types based on role:
    - Inlet: U fixedValue, p zeroGradient, k fixedValue, epsilon fixedValue, nut calculated
    - Outlet: U pressureInletOutletVelocity, p fixedValue, k/epsilon zeroGradient, nut calculated
    - Wall: U noSlip/fixedValue (0), p zeroGradient, k kqRWallFunction, epsilon epsilonWallFunction, nut nutkWallFunction
    - Symmetry: symmetry for all fields
    - Empty: empty for all fields
  - If the user provides specific values, use them; otherwise use sensible defaults from reference (e.g., U=10 m/s, k=0.375, epsilon=0.125, nut=0, p=0).
- After creating all fields, run `reconcile_boundary_fields(apply_missing=true)` to ensure full coverage.
- Run `validate_case_static` to confirm no static errors.

## Repair/Setup Plan Requirements
1. Inspect mesh boundary and infer patch roles.
2. Confirm user boundary requirements if available.
3. For each field (U, p, k, epsilon, nut):
   - Determine appropriate dimensions and internalField.
   - Build a boundaryField dictionary with one entry per mesh patch, using the role-based types above.
   - Call `create_field_file` with those arguments.
4. Call `reconcile_boundary_fields(apply_missing=true)`.
5. Call `validate_case_static`.

## Validation Requirements
- After `reconcile_boundary_fields`, every mesh patch must have a boundary condition in every field file.
- `validate_case_static` must pass (no fatal errors).
- If the solver later fails with boundary condition errors, re-examine the field files and patch roles.

## Evidence And Limits
- This skill is derived from a successful setup of a backward-facing step simpleFoam case using the simpleCar reference.
- The boundary condition types are standard for incompressible steady RAS with wall functions.
- The internal field values (U=10 m/s, k=0.375, epsilon=0.125) are from the reference and may not be appropriate for all cases. The agent should adjust them based on user intent or additional reference data.
- The skill is limited to simpleFoam, incompressible, steady RAS with standard wall-function turbulence models.
- It does not cover multiphase, compressible, or transient setups.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_initial_fields_with_reconc_a7e62b-b14c2fda`

## Purpose
Guide the setup of initial field files (0/U, 0/p, 0/k, 0/epsilon, 0/nut) for a simpleFoam steady RANS case. The skill ensures boundary conditions are consistent with the mesh patches and user requirements, and reconciles any missing or extra patches.

## Typical Symptoms
- Missing or mismatched boundary patches in 0/* field files after cloning a reference case.
- validate_case_static reports boundary_field_inconsistent (missing patches) or boundary_patch_type_mismatch (e.g., symmetry applied to a patch-typed patch).
- Solver fails with parse errors due to absent boundary conditions for some mesh patches.

## Diagnostic Checklist
1. Call inspect_mesh_boundary to list all mesh patches and their types.
2. Call infer_patch_roles to obtain semantic roles (inlet, outlet, wall, empty, symmetry).
3. Review the user's boundary requirements: which patches should be inlet, outlet, wall, symmetry, empty.
4. Check if any 0/ field files exist; if they do, read them to see current boundaryField entries.

## Relevant Files
- 0/U
- 0/p
- 0/k
- 0/epsilon
- 0/nut

## Allowed Modification Scope
- Write new 0/ field files using write_openfoam_file.
- Use reconcile_boundary_fields with apply_missing=true to add missing mesh patches and optionally remove extra patches.
- Do NOT modify constant/polyMesh or constant/transportProperties/turbulenceProperties.

## Forbidden Actions
- Do not hardcode internalField values unless derived from a validated reference or user intent.
- Do not delete mesh files.
- Do not write field files with boundary conditions that contradict the mesh patch type (e.g., symmetry on a patch-typed patch).

## MCP Tool Guidance
- inspect_mesh_boundary: returns patch names and types.
- infer_patch_roles: returns inferred roles (inlet, outlet, wall, etc.) for each patch.
- write_openfoam_file: creates a structured OpenFOAM field file. Provide full FoamFile header, dimensions, internalField, and boundaryField with entries for each resolved patch.
- reconcile_boundary_fields: compares the field's boundaryField against mesh patches and can add missing patches or remove extra ones. Use apply_missing=true to ensure all mesh patches are present.
- validate_case_static: run after modifications to confirm no boundary inconsistencies.

## Repair/Setup Plan Requirements
1. Determine internalField values for each field from the user's physics requirements or from a trusted reference case. If uncertain, prompt the user or use conservative defaults (e.g., uniform 0 for p and nut, moderate turbulence values for k and epsilon).
2. Map the user's boundary requirements to the actual mesh patch names. For each patch role:
   - inlet: typically fixedValue for U, k, epsilon; zeroGradient for p; calculated for nut.
   - outlet: pressureInletOutletVelocity for U; fixedValue for p (0); zeroGradient for k, epsilon; calculated for nut.
   - wall (no-slip): noSlip for U; zeroGradient for p; kqRWallFunction for k; epsilonWallFunction for epsilon; nutkWallFunction for nut.
   - symmetry: symmetry for all fields.
   - empty: empty for all fields.
3. Write each field file with write_openfoam_file, ensuring the dictionary structure matches OpenFOAM format.
4. After writing all fields, call reconcile_boundary_fields with apply_missing=true to add any mesh patches that were not explicitly listed (e.g., bottom, center) and to remove any extra patches that do not exist in the mesh.
5. Run validate_case_static. If findings remain, adjust the field entries accordingly (e.g., change a patch type from symmetry to zeroGradient if the mesh patch is of type patch).

## Validation Requirements
- validate_case_static must return zero findings after reconciliation.
- All five fields must have boundaryField entries for every mesh patch.
- No boundary_patch_type_mismatch: symmetry and empty must only be on mesh patches of those types.

## Evidence And Limits
- This skill is derived from a successful setup of a 2D zero-pressure-gradient flat plate RANS case (simpleFoam) with a mesh containing patches: back(empty), bottom(wall), center(symmetryPlane), front(empty), inlet(patch), outlet(patch), top(patch).
- The pattern works when the mesh is supplied and the user provides boundary requirements. It does not prescribe specific internalField values; those must be supplied by the user or inferred from a reference.
- The skill is guidance only; the agent must inspect the mesh and user intent before writing files.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_reconcile_boundary_fields_after_copy_5f2435-babc0d69`

## Purpose
Automatically reconcile boundary conditions of 0/ field files with the mesh boundary after copying a reference case to a new mesh. This prevents solver failures due to missing patches.

## Typical Symptoms
- Field files contain fewer boundaryField entries than the mesh has patches.
- Static validation reports missing or unreferenced patches.
- Solver fails with "unable to set boundary condition" errors.

## Diagnostic Checklist
1. Use inspect_mesh_boundary to list all mesh patches.
2. Inspect each field file (0/U, 0/p, 0/k, 0/epsilon, 0/nut) to check which patches are present.
3. If patches are missing, proceed with reconciliation.

## Relevant Files
- constant/polyMesh/boundary
- 0/U, 0/p, 0/k, 0/epsilon, 0/nut

## Allowed Modification Scope
- Only modify 0/* field files via reconcile_boundary_fields.
- Do not edit system/ or constant/ files unless related to boundary mapping.

## Forbidden Actions
- Do not manually delete or add patches to field files.
- Do not change mesh files.

## MCP Tool Guidance
- Call `reconcile_boundary_fields` with `apply_missing=true` to automatically add missing patches and assign appropriate boundary condition types.
- After the tool runs, call `validate_case_static` to confirm no fatal issues.

## Repair/Setup Plan Requirements
1. If you detect that the copied field files lack some mesh patches, use `reconcile_boundary_fields`.
2. After reconciliation, always run `validate_case_static`.

## Validation Requirements
- The static validation must pass with no fatal findings related to boundary field mismatches.

## Evidence And Limits
- This skill is based on a successful setup of a backward-facing step case using simpleFoam and a reference simpleCar case. The tool added missing patches (back, bottom, center1, center2, front, outlet, top) with types empty, symmetry, zeroGradient, and noSlip as appropriate.
- The skill is safe for any incompressible RAS case with a similar mesh boundary structure, but the agent should verify that the automatically assigned types are physically correct for the target flow.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_airfoil_fields_from_mesh_42ca60-22c010e9`

## Purpose
This skill configures initial field files (0/U, 0/p, 0/k, 0/omega, 0/nut) for a steady incompressible turbulent RANS case using simpleFoam on a 2D airfoil mesh. It ensures the boundary conditions are compatible with the mesh patches and the physics, and removes any incompatible function objects from system/controlDict.

## Typical Symptoms
- Newly constructed case for simpleFoam RANS but missing or incomplete 0/ field files.
- Boundary conditions do not match the mesh patches (e.g., missing patches, wrong types).
- The controlDict contains a functions block that references an unavailable external file (e.g., forces).
- The user has specified boundary requirements like inlet, outlet, wall, empty.

## Diagnostic Checklist
1. Use inspect_mesh_boundary to list patch names and types.
2. Use infer_patch_roles to map patches to semantic roles (inlet, outlet, wall, empty).
3. Check if any of the required field files (U, p, k, omega, nut) are missing or contain unresolved #include directives.
4. Inspect system/controlDict for a functions block that includes an unavailable file (e.g., #include "forces").
5. Confirm that the user has provided freestream velocity, turbulence intensity/length scale, or reference values; if not, use typical defaults (e.g., U=10 m/s, k=0.001 m2/s2, omega=1 s-1) and warn the user.

## Relevant Files
- system/controlDict (remove functions block if forces not available)
- 0/U, 0/p, 0/k, 0/omega, 0/nut (to be created or overwritten)

## Allowed Modification Scope
- Write new 0/ field files using create_field_file or write_openfoam_file.
- Patch the application entry in system/controlDict to "simpleFoam" if incorrect.
- Remove the "functions" block from system/controlDict if it contains an unavailable #include.
- Use reconcile_boundary_fields with apply_missing=true to add any missing patches after field creation.
- Run validate_case_static at the end.

## Forbidden Actions
- Do not modify mesh files (constant/polyMesh/*).
- Do not set boundary condition values without user confirmation if the user has not explicitly provided them; if uncertain, ask the user or use default values with a warning.
- Do not remove functions blocks that contain user-requested function objects.

## MCP Tool Guidance
- inspect_mesh_boundary: Use to obtain patch names and types.
- infer_patch_roles: Use to determine semantic roles (inlet, outlet, wall, empty).
- create_field_file: Preferred for creating structured field files; provide field name, foam class, dimensions, internalField, and boundaryField.
- write_openfoam_file: Alternative if full file content is needed; use carefully.
- patch_dictionary_entry: To set the application in controlDict.
- remove_dictionary_block: To remove the functions block if it causes issues.
- reconcile_boundary_fields: Apply with apply_missing=true after field creation to ensure all mesh patches are covered.
- validate_case_static: Run after all modifications to verify case integrity.

## Repair/Setup Plan Requirements
The setup plan must follow these steps:
1. Inspect the mesh boundary to identify patch names and types.
2. Infer patch roles to map each patch to inlet, outlet, wall, or empty.
3. For each field (U, p, k, omega, nut), create a field file with the following boundary condition types:
   - U: inlet fixedValue, outlet inletOutlet, wall noSlip, empty empty.
   - p: inlet zeroGradient, outlet fixedValue, wall zeroGradient, empty empty.
   - k: inlet fixedValue, outlet inletOutlet, wall kqRWallFunction, empty empty.
   - omega: inlet fixedValue, outlet inletOutlet, wall omegaWallFunction, empty empty.
   - nut: wall nutkWallFunction, inlet/outlet calculated, empty empty.
   The values should be set based on the user's freestream conditions. If not provided, use typical external aerodynamics defaults: U = (10 0 0) m/s, p = 0 m2/s2, k = 0.001 m2/s2, omega = 1 s-1. Warn the user about these defaults.
4. If system/controlDict contains a functions block that includes an unavailable file (e.g., forces), remove the functions block using remove_dictionary_block.
5. Patch the application entry in controlDict to "simpleFoam" if necessary.
6. Run reconcile_boundary_fields with apply_missing=true to add any missing patches and ensure full coverage.
7. Run validate_case_static to confirm the case is ready.

## Validation Requirements
- After setup, run validate_case_static and ensure no critical errors.
- The solver should start without missing-field or boundary-type errors.
- The simulation should complete successfully (as evidenced by the trace).

## Evidence And Limits
- This skill was derived from a successful setup of the 2DANW airfoil case using simpleFoam with k-omega SST turbulence model.
- The mesh had patches: back (empty), front (empty), inlet (patch), outlet (patch), wing (wall). The mapping was straightforward.
- The default values (U=10, k=0.001, omega=1) are not universal; they should be treated as placeholders and adjusted for the specific case.
- The skill assumes the user intends to use a RANS turbulence model with standard wall functions (kqRWallFunction, omegaWallFunction, nutkWallFunction). If other wall models are required, the boundary conditions must be adapted.
- The removal of the functions block is specific to the absence of the forces file; if the user needs force monitoring, the skill should not remove the block.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_fields_from_ref_mesh_fb53b9-be504a76`

## Purpose

Guide the setup of initial field files (U, p, k, epsilon, nut) for a steady incompressible simpleFoam RANS case when a reference case exists but the new mesh has different patch names. The skill reuses the boundary condition types from the reference and maps them to the current mesh patches, while keeping internal field values as defaults that must be confirmed.

## Typical Symptoms

- The agent is asked to build a new case from a reference case with a different mesh.
- The reference case contains 0.orig/ field files with correct BC types but the patch names do not match the new mesh.
- The new mesh has patches like 'bottom_wall', 'top_wall', 'inlet', 'outlet', 'center1', 'center2', 'front', 'back' while the reference had 'body', 'upperWall', 'lowerWall', 'inlet', 'outlet', 'frontAndBack', etc.

## Diagnostic Checklist

1. Inspect the mesh boundary with `inspect_mesh_boundary` to get exact patch names and types.
2. Use `infer_patch_roles` to map each patch to a semantic role (inlet, outlet, wall, symmetry, empty).
3. Examine the reference field files to understand the BC type assigned to each role (e.g., which patches get `fixedValue`, `zeroGradient`, `noSlip`, `kqRWallFunction`, `epsilonWallFunction`, `nutkWallFunction`, `symmetry`, `empty`, `calculated`).
4. For each field, construct the boundaryField by mapping the reference BC types to the new patch names according to role.
5. Use `write_openfoam_file` to create each field file with the internalField values taken from the reference (or from user input if provided).
6. Run `reconcile_boundary_fields` with `apply_missing=true` to ensure every mesh patch is covered.
7. Run `validate_case_static` and fix any reported issues.

## Relevant Files

- `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut` (the initial field files)
- `constant/polyMesh/boundary` (mesh patches)
- Reference case field files (e.g., `0.orig/U`, `0.orig/p`, etc.)

## Allowed Modification Scope

- Write new field files or overwrite existing ones (with backup).
- Use `patch_boundary_field` or `create_field_file` as alternatives to full file writes.
- Adjust internalField values only with user confirmation.

## Forbidden Actions

- Do not edit mesh files.
- Do not hardcode physical values without user agreement.

## MCP Tool Guidance

- `inspect_mesh_boundary`: required to get patch names.
- `infer_patch_roles`: helps mapping roles but may not be definitive; cross-check with reference semantics.
- `write_openfoam_file`: use to write complete field files when the content is fully determined.
- `create_field_file`: alternative if the agent prefers structured creation.
- `reconcile_boundary_fields`: mandatory after writing fields to cover any missing patches.
- `validate_case_static`: mandatory before solver execution.

## Repair/Setup Plan Requirements

1. Obtain mesh patch list.
2. Determine role for each patch (inlet, outlet, wall, symmetry, empty).
3. From reference, identify which BC type is used for each role.
4. For each field, map the BC types to the new mesh patches. If a role has multiple BC types in the reference (e.g., different wall treatments), decide based on the specific patch (e.g., no-slip walls get `noSlip` for U, wall functions for turbulence).
5. Use the internalField values from the reference, but flag to the user that these are defaults and must be verified for the new problem.
6. Write fields, reconcile, validate.

## Validation Requirements

- Boundary fields must cover all mesh patches.
- Static validation must pass.
- Solver must run to completion without floating-point exceptions.

## Evidence And Limits

- This skill is based on a successful setup of a backward-facing step case using simpleCar as reference. The internal field values (U=10, k=0.375, epsilon=0.125) were taken from the reference and are not universal; the agent must warn the user and, if possible, compute appropriate values from the problem specification.
- The skill is applicable only when a reference simpleFoam RANS case is available and the physics are incompressible, steady, turbulent.
- The skill does not handle the removal of extra blocks (like `functions` in controlDict or `porosity` in fvOptions) from the reference case; that cleanup is a separate concern.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_reconcile_inherited_fields_to_mesh_9713ad-54ac41f8`

## Purpose

When a new OpenFOAM case is set up by copying field files from a reference case, the boundary patches in the 0/ field files often do not match the current mesh patches. This guidance skill teaches the agent to use the `reconcile_boundary_fields` tool to automatically add missing mesh patches and remove extraneous reference patches, rather than attempting to manually construct new field files from scratch.

## Typical Symptoms

- Static validation errors such as "field contains patches not present in mesh" and "field is missing mesh patches".
- The setup agent tried to use `create_field_file` to write a new field file with hardcoded boundary conditions, and the tool failed because the `boundary_field` argument was not a valid mapping of patch names to OpenFOAM patch bodies.

## Diagnostic Checklist

1. Inspect the mesh boundary patches with `inspect_mesh_boundary`.
2. Inspect the existing field files (e.g., `read_openfoam_file` for `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut`).
3. Compare the patch names in the field files with the mesh patches.
4. If mismatches exist, proceed to reconciliation.

## Relevant Files

- `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut` (and any other inherited field files).
- `constant/polyMesh/boundary` (for mesh patch information).

## Allowed Modification Scope

- The `reconcile_boundary_fields` tool may add missing patch entries to the boundaryField of each field file and remove patch entries that are not present in the mesh.
- The tool will not modify the internalField or dimensions, only the boundaryField.
- After reconciliation, the field files should cover all mesh patches with appropriate default boundary types (e.g., `zeroGradient`, `empty` for empty patches).

## Forbidden Actions

- Do not attempt to create new field files from scratch using `create_field_file` when the sole purpose is to fix boundary patch mismatches; the inherited files already contain the correct internalField and dimensions.
- Do not manually edit boundaryField patches unless `reconcile_boundary_fields` cannot resolve a specific type mismatch (e.g., a patch that requires a particular wall function).

## MCP Tool Guidance

- `reconcile_boundary_fields`: call with `apply_missing=true` to automatically add missing mesh patches and remove extraneous patches. The tool will return a report of changes and suggestions.
- `validate_case_static`: call after reconciliation to verify that all boundary_field_inconsistent errors are resolved.

## Repair/Setup Plan Requirements

1. If the case was set up by copying reference field files, do not discard them.
2. Call `reconcile_boundary_fields` with `apply_missing=true`.
3. Call `validate_case_static`; if errors persist, inspect the specific findings and consider manual patching only for type mismatches that the tool could not resolve automatically.

## Validation Requirements

- After reconciliation, `validate_case_static` must report no boundary_field_inconsistent findings.
- If boundary_patch_type_mismatch errors remain (e.g., an empty patch assigned zeroGradient instead of empty), the tool's suggestions should be applied manually using `patch_boundary_field` or `patch_dictionary_entry`.

## Evidence And Limits

- This skill is derived from a successful workflow where the repair agent resolved 14 boundary_field_inconsistent findings by calling `reconcile_boundary_fields` with `apply_missing=true` on five field files (`U`, `p`, `k`, `epsilon`, `nut`). The subsequent static validation passed, and the solver `simpleFoam` completed successfully.
- The skill is limited to cases where the internalField and dimensions are already correct and only the boundary patch map needs to be aligned with the mesh. It does not guarantee that the boundary conditions are physically appropriate for the simulation; the user must verify that the default types (e.g., zeroGradient) are suitable for their physics.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_simplefoam_rans_airfoil_field_files_b6a30a-1fcde71d`

# setup_simplefoam_rans_airfoil_field_files

## Purpose
Automate the creation of initial 0/ field files for a **simpleFoam RANS** simulation of an **external flow** over an airfoil with a **no-slip wing**, a **freestream inlet**, a **pressure outlet**, and **empty front/back** patches. The skill writes the five standard field files `U`, `p`, `k`, `omega`, and `nut` with the appropriate boundary conditions, then reconciles them against the mesh and validates the case statically.

## Typical Symptoms
- The case is a new setup: the `0/` directory contains only include-file stubs, or the field files are missing entirely.
- The user has specified boundary requirements: `wing` (noSlip), `inlet` (freestream), `outlet` (pressureOutlet), `front` and `back` (empty).
- The mesh has been provided and its boundary patches are known to be `back`, `front`, `inlet`, `outlet`, `wing`.

The solver would fail without these files, or with inappropriate boundary types.

## Diagnostic Checklist
1. **Inspect the mesh boundary** with `inspect_mesh_boundary` to confirm the patch names and types.
2. Verify that the user requirements match the mesh patches: `wing` exists and is a wall, `inlet` and `outlet` are patches, `front` and `back` are empty.
3. Check that `system/controlDict` has `application simpleFoam`. If not, patch it.
4. Ensure `constant/transportProperties` and `constant/turbulenceProperties` are present.
5. If the above holds, proceed to write the field files.

## Relevant Files
- `0/U`
- `0/p`
- `0/k`
- `0/omega`
- `0/nut`
- `system/controlDict` (only to verify the application)

## Allowed Modification Scope
- Overwrite the five field files with the boundary conditions described below.
- The internalField of each file must be filled with **user-provided physical values** (freestream velocity, turbulent kinetic energy, specific dissipation rate, etc.) or with placeholder values that are clearly marked for later refinement.
- The `application` entry in `system/controlDict` may be patched to `simpleFoam` if missing.
- No other files may be modified.

## Forbidden Actions
- Do **not** edit any file inside `constant/polyMesh`.
- Do **not** hardcode physical values such as `internalField uniform (1 0 0)` for `U` or `uniform 1.5e-4` for `k` unless the user explicitly provides them. Use the Reynolds number and turbulence parameters supplied by the user, or write `uniform 0` and add a comment that the value must be updated.
- Do **not** write field files before inspecting the mesh boundary.

## MCP Tool Guidance
- `inspect_mesh_boundary`: call first to obtain the list of patch names and types.
- `write_openfoam_file`: call once for each of the five field files. The content must follow the pattern below, with boundary types adapted to the mesh patches.
- `reconcile_boundary_fields`: call with `apply_missing=true` after all files are written to add any missing patches.
- `validate_case_static`: call after reconciliation to catch any remaining static errors.

## Repair/Setup Plan Requirements
After confirming the mesh patches, write the following five files:

### 0/U
```
FoamFile
{
    version     2.0;
    format      ascii;
    class       volVectorField;
    object      U;
}
dimensions      [0 1 -1 0 0 0 0];
internalField   uniform (0 0 0);   // replace with user's freestream velocity
boundaryField
{
    inlet   { type fixedValue; value $internalField; }
    outlet  { type inletOutlet; inletValue uniform (0 0 0); value $internalField; }
    wing    { type noSlip; }
    front   { type empty; }
    back    { type empty; }
}
```

### 0/p
```
FoamFile
{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      p;
}
dimensions      [0 2 -2 0 0 0 0];
internalField   uniform 0;
boundaryField
{
    inlet   { type zeroGradient; }
    outlet  { type fixedValue; value uniform 0; }
    wing    { type zeroGradient; }
    front   { type empty; }
    back    { type empty; }
}
```

### 0/k
```
FoamFile
{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      k;
}
dimensions      [0 2 -2 0 0 0 0];
internalField   uniform 0;   // replace with user's turbulent kinetic energy
boundaryField
{
    inlet   { type fixedValue; value $internalField; }
    outlet  { type inletOutlet; inletValue $internalField; value $internalField; }
    wing    { type kqRWallFunction; value $internalField; }
    front   { type empty; }
    back    { type empty; }
}
```

### 0/omega
```
FoamFile
{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      omega;
}
dimensions      [0 0 -1 0 0 0 0];
internalField   uniform 0;   // replace with user's specific dissipation rate
boundaryField
{
    inlet   { type fixedValue; value $internalField; }
    outlet  { type inletOutlet; inletValue $internalField; value $internalField; }
    wing    { type omegaWallFunction; value $internalField; }
    front   { type empty; }
    back    { type empty; }
}
```

### 0/nut
```
FoamFile
{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      nut;
}
dimensions      [0 2 -1 0 0 0 0];
internalField   uniform 0;
boundaryField
{
    wing    { type nutkWallFunction; value uniform 0; }
    inlet   { type calculated; value uniform 0; }
    outlet  { type calculated; value uniform 0; }
    front   { type empty; }
    back    { type empty; }
}
```

After writing, call `reconcile_boundary_fields(apply_missing=true)` and then `validate_case_static`.

## Validation Requirements
- `reconcile_boundary_fields` must report no missing patches for the active field files.
- `validate_case_static` must return empty findings.
- The solver must start without boundary-related errors.

## Evidence And Limits
- This skill is derived from the successful setup of the **NACA 0012 steady RANS** case (segment `e2e-tmr-naca-20260622-batch028-skill-evolution:setup:0`).
- It works when the mesh has exactly the patches `wing`, `inlet`, `outlet`, `front`, and `back` with the types wall, patch, patch, empty, empty.
- The boundary types are standard for a freestream-velocity inlet, a pressure outlet, a no-slip wall, and empty 2D boundaries.
- The internalField values must be supplied by the user or derived from the flow conditions (Reynolds number, turbulence intensity, length scale). The skill does **not** provide these values; it writes a placeholder and marks them for replacement.
- If the mesh patch names differ, the skill must be skipped and the user must be asked to map their patches.
- The skill is not applicable to compressible, multiphase, or transient solvers.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_reconcile_field_files_to_mesh_after_create_59a4af-f7e36989`

## Purpose

When building a new OpenFOAM case from a reference, the initial field files (0/U, 0/p, 0/k, etc.) often contain boundaryField entries that match the reference mesh but not the current case mesh. This skill guides the agent to reconcile those field files to the actual mesh by inspecting the mesh boundary, comparing it to the field entries, and applying the `reconcile_boundary_fields` tool to fill missing patches and correct type mismatches.

## Typical Symptoms

- `validate_case_static` or `validate_openfoam_file_content` reports `boundary_field_inconsistent: missing patches (bottom, center)`.
- `boundary_patch_type_mismatch: mesh patch top has type patch, but field patch top uses type symmetry`.
- The solver fails at startup because boundary conditions are not defined for all mesh patches.

## Diagnostic Checklist

1. Call `inspect_mesh_boundary` to obtain the list of patch names and their types.
2. Use `infer_patch_roles` to map semantic roles (wall, inlet, outlet, empty, symmetry, etc.) to the mesh patches.
3. Read the existing field files (0/U, 0/p, 0/k, 0/epsilon, 0/nut) with `read_openfoam_file` and compare the boundaryField patch names to the mesh patch list.
4. If any mesh patch is missing or has a type mismatch, call `reconcile_boundary_fields` with `apply_missing=true`.
5. Re-run `validate_case_static` to confirm the field files are consistent with the mesh.

## Relevant Files

- `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut` (and any other field files).
- `constant/polyMesh/boundary` (inspected via `inspect_mesh_boundary`).

## Allowed Modification Scope

- You may modify the boundaryField entries of the field files using `reconcile_boundary_fields`, `patch_boundary_field`, or `create_field_file`.
- You may also add a single patch entry with `patch_boundary_field` if `reconcile_boundary_fields` does not apply automatically.

## Forbidden Actions

- Do not edit the mesh files in `constant/polyMesh`.
- Do not hardcode patch names before inspecting the mesh.
- Do not apply constraint types like `symmetry` or `cyclic` to patches of type `patch`; use non-constraint alternatives (e.g., `zeroGradient`, `slip`).

## MCP Tool Guidance

- `inspect_mesh_boundary`: required to know the actual patch names and types.
- `infer_patch_roles`: provides semantic mapping to guide boundary condition selection.
- `reconcile_boundary_fields`: the primary tool; call with `apply_missing=true` to automatically add missing patches with appropriate types.
- `validate_case_static`: runs after reconciliation to verify consistency.
- `validate_openfoam_file_content`: can be used to check individual field files before calling reconcile.

## Repair/Setup Plan Requirements

1. Always inspect the mesh before writing field files.
2. If the user provides explicit boundary requirements (e.g., plate -> no-slip, inlet -> freestream), map them to the actual mesh patch names.
3. After creating or updating field files, immediately call `reconcile_boundary_fields` with `apply_missing=true`.
4. Follow with `validate_case_static`.

## Validation Requirements

- `validate_case_static` must return no findings.
- If findings persist, re-inspect the mesh and field files to identify the remaining mismatch.

## Evidence And Limits

- This skill is based on successful setup of a simpleFoam RANS flat plate case where the mesh patch names (bottom, center, top, etc.) differed from the reference (plate, inlet, outlet, top, front, back).
- The internal field values, turbulence model, and transport properties are not covered by this skill; they must be set according to the user's physics requirements.
- The skill is safe to apply to any simpleFoam-like setup with imported mesh; however, for non-constraint mesh patches, the automated reconciliation may choose a generic type (e.g., zeroGradient) that the user may later want to override with a specific boundary condition.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_nut_calculated_patch_value_required_5c5fbc-f0fb539d`

## Purpose

This skill ensures that the turbulent viscosity field `nut` is correctly initialized with value entries for all calculated-type patches, preventing the `boundary_patch_value_missing` validation error. The standard initial condition is `uniform 0`.

## Typical Symptoms

- `validate_openfoam_file_content` returns `boundary_patch_value_missing` for `0/nut` patches of type `calculated` (e.g., inlet, outlet).
- The error message explicitly states that a patch uses type `calculated` but does not define `value`.

## Diagnostic Checklist

1. Inspect the mesh boundary using `inspect_mesh_boundary` to list all patch names and types.
2. Inspect the current `0/nut` file with `read_openfoam_file` or `inspect_openfoam_dict`.
3. Identify every patch whose `type` is `calculated` and that does not have a `value` entry.
4. Run `validate_openfoam_file_content` on `0/nut` to confirm the precise error locations.

## Relevant Files

- `0/nut`
- `constant/polyMesh/boundary` (mesh boundary, read-only)

## Allowed Modification Scope

- Add `value uniform 0;` inside any `calculated` patch block in `0/nut` that lacks it.
- Do not change the patch `type`.
- Do not modify other field files.

## Forbidden Actions

- Do not delete or overwrite the entire `0/nut` file unless it is completely absent.
- Do not copy `nut` from a reference case without first reconciling boundary patches.

## MCP Tool Guidance

- `inspect_mesh_boundary` – required to learn patch names and types.
- `patch_boundary_field` – to add a missing `value` entry to a specific patch.
- `validate_openfoam_file_content` – to verify the fix.
- `write_openfoam_file` – only if the file does not exist and must be created from scratch; in that case, include `value uniform 0` for every calculated patch from the start.

## Repair/Setup Plan Requirements

When setting up the nut field:

1. Obtain the list of patch names from the mesh.
2. For each patch:
   - If it is a wall (e.g., wing), use `type nutkWallFunction; value uniform 0;`.
   - If it is empty (e.g., front, back), use `type empty;` (no value).
   - For all other patches (inlet, outlet, etc.), use `type calculated; value uniform 0;`.
3. Write the file and immediately validate it.

When repairing an existing nut file:

1. Run `validate_openfoam_file_content` on `0/nut`.
2. For each `boundary_patch_value_missing` error, call `patch_boundary_field` with the patch name and a block containing `value uniform 0;`.
3. Re-validate.

## Validation Requirements

- After applying the repair, `validate_openfoam_file_content` must return no findings.
- The nut file must be checked along with other field files using `validate_case_static` before running the solver.

## Evidence And Limits

- This skill is derived from a successful setup of a NACA 0012 RANS case with `simpleFoam`.
- The patch names `inlet` and `outlet` were treated as `calculated`, `wing` as `nutkWallFunction`, and `front`/`back` as `empty`.
- The value `uniform 0` is the standard initial condition for nut and is safe for all incompressible external aerodynamics cases.
- If the case uses a different turbulence model or patch roles, the agent must still ensure that every `calculated` patch has a `value` entry; the value may remain `uniform 0` unless the user specifies otherwise.

## Merged Candidate Evidence

Source proposal: `proposal-setup_simplefoam_laminar_implicit_ami_initial_fields_a5afc0-b2d308ee`

## Purpose

This skill guides the creation of initial field files (0/U and 0/p) for a simpleFoam laminar steady-state simulation that uses implicit cyclicAMI (Arbitrary Mesh Interface) boundaries. It ensures that the field boundary conditions are correctly mapped from the user's logical patch requirements to the actual mesh patch names, and that the implicit coupling flag is set on the pressure field's cyclicAMI patches.

## Typical Symptoms

- The case is a fresh setup for a simpleFoam laminar AMI simulation.
- The fluid is incompressible, Newtonian, steady-state, and laminar.
- The user provides boundary requirements: inlet velocity (e.g., uniform (1 0 0)), outlet pressure (uniform 0), slip walls, and a pair of cyclicAMI patches.
- The mesh contains at least the following patches: left (inlet), right (outlet), top, bottom, frontAndBack (empty), AMI1, AMI2.

## Diagnostic Checklist

1. Inspect mesh boundary with `inspect_mesh_boundary` to obtain patch names and types.
2. Use `infer_patch_roles` to confirm that `frontAndBack` is an empty patch and that the other patches are not automatically identified.
3. Map user boundary requirements to mesh patches:
   - Inlet -> left (fixedValue for velocity, zeroGradient for pressure).
   - Outlet -> right (zeroGradient or inletOutlet for velocity, fixedValue 0 for pressure).
   - Slip walls -> top, bottom (slip or zeroGradient for velocity, zeroGradient for pressure).
   - CyclicAMI -> AMI1, AMI2 (cyclicAMI for both fields; pressure must include `useImplicit true`).
   - Empty -> frontAndBack (empty for both fields).
4. Inspect existing 0/U and 0/p with `inspect_openfoam_dict` to see if they already exist and whether they are correct.
5. Validate the intended file content with `validate_openfoam_file_content` before writing.

## Relevant Files

- `0/U` (velocity field)
- `0/p` (pressure field)
- `constant/polyMesh/boundary` (mesh patches)
- `system/controlDict` (application entry, should be `simpleFoam`)

## Allowed Modification Scope

- Write new `0/U` and `0/p` files only if they are missing or contain incorrect boundary types.
- Use `patch_dictionary_entry` to set the `application` entry in `system/controlDict` to `simpleFoam` if missing.
- Use `reconcile_boundary_fields` with `apply_missing=true` to add any missing patches to all field files (including `0/cellToRegion`).

## Forbidden Actions

- Do not modify `constant/polyMesh` files.
- Do not add turbulence model fields (k, epsilon, nut, etc.) for a laminar case.
- Do not add `useImplicit` to the velocity field's cyclicAMI patches; it is only for the pressure field.
- Do not replace the entire `system/controlDict` or `system/fvSolution`; only patch the application entry if needed.

## MCP Tool Guidance

- `inspect_mesh_boundary`: returns patch names and types; essential for mapping.
- `infer_patch_roles`: confirms empty patches; may not identify inlet/outlet/wall roles automatically.
- `validate_openfoam_file_content`: use before writing to check that proposed content is syntactically valid and consistent with the mesh.
- `write_openfoam_file`: writes the field file; backup is created automatically.
- `reconcile_boundary_fields`: ensures every mesh patch appears in every field file; run after all field writes.
- `validate_case_static`: runs static checks; must pass with no findings.

## Repair/Setup Plan Requirements

1. (Mandatory) Call `inspect_mesh_boundary` to get patch names.
2. (Optional) Call `infer_patch_roles` to confirm empty patch.
3. (Optional) Inspect existing `0/U` and `0/p` with `inspect_openfoam_dict`.
4. (Conditional) If `0/U` does not exist or is incorrect, construct the U field content:
   - Class: `volVectorField`
   - Dimensions: `[0 1 -1 0 0 0 0]`
   - Internal field: `uniform (0 0 0)`
   - Boundary field:
     - Inlet patch: `type fixedValue; value uniform (<inlet velocity>);`
     - Outlet patch: `type zeroGradient;` (or `inletOutlet` if prescribed)
     - Slip wall patches: `type slip;` (or `uniformFixedValue` with zero velocity if slip is not available)
     - CyclicAMI patches: `type cyclicAMI;`
     - Empty patch: `type empty;`
5. (Conditional) If `0/p` does not exist or is incorrect, construct the p field content:
   - Class: `volScalarField`
   - Dimensions: `[0 2 -2 0 0 0 0]`
   - Internal field: `uniform 0`
   - Boundary field:
     - Inlet patch: `type zeroGradient;`
     - Outlet patch: `type fixedValue; value uniform 0;`
     - Slip wall patches: `type zeroGradient;`
     - CyclicAMI patches: `type cyclicAMI; useImplicit true;`
     - Empty patch: `type empty;`
6. Validate each file content with `validate_openfoam_file_content` before writing.
7. Write the files with `write_openfoam_file`.
8. Run `reconcile_boundary_fields` with `apply_missing=true`.
9. Run `validate_case_static` and verify no findings.
10. (Optional) Run a short solver smoke test to confirm startup.

## Validation Requirements

- After all field files are written, static validation must pass (no findings).
- The solver must start without error (e.g., no missing patch errors, no FPE on first iteration).
- The skill does not guarantee convergence; it only ensures the case is well-formed for the solver to begin.

## Evidence And Limits

- This skill is derived from the successful setup of the OpenFOAM tutorial `basic/simpleFoam/implicitAMI`.
- The mesh contained patches: left, right, top, bottom, frontAndBack, AMI1, AMI2.
- The user boundary requirements were: inlet velocity (1 0 0) on left, outlet pressure 0 on right, slip on top/bottom, implicit cyclicAMI on AMI1/2.
- The skill is only applicable when the user explicitly requests a laminar simpleFoam simulation with implicit cyclicAMI and provides clear boundary conditions.
- It does not handle moving mesh, dynamic mesh, or non-Newtonian fluids.
- If the mesh patch names differ significantly from the expected set, the agent must map the user requirements manually (using patch size, position, or naming hints) and cannot rely on this skill alone.

## Merged Candidate Evidence

Source proposal: `proposal-setup_setup_remove_fvoptions_block_missing_cellzone_166f66-b9983883`

## Purpose

When a case is constructed from a reference (e.g., simpleCar) and the target mesh has no cellZones or lacks a specific cellZone, fvOptions blocks that depend on a missing cellZone will cause the solver to fail. This skill guides the agent to inspect fvOptions for such blocks and remove them safely.

## Typical Symptoms

- Solver error: "Cannot find cellZone <name>" when the fvOptions block references a cellZone that does not exist in the mesh.
- During setup, after reconciling fields, the case still contains fvOptions blocks that reference cellZones not in the mesh.

## Diagnostic Checklist

1. Run `inspect_mesh_boundary` to check the mesh's available cellZones (the output may include cellZones if present; if not, the mesh has no cellZones).
2. Use `inspect_openfoam_dict` on `system/fvOptions` to list all blocks and their entries.
3. For each block, look for the entry `cellZone` or any reference to a cellZone.
4. If the referenced cellZone is not present in the mesh, proceed to remove the block.

## Relevant Files

- `system/fvOptions` – the file containing solver constraints like porosity, MRF, etc.

## Allowed Modification Scope

- Remove individual blocks from `system/fvOptions` using `remove_dictionary_block`.
- Do not edit the content of the block; removal is the only safe action when the required cellZone is missing.

## Forbidden Actions

- Do not delete the entire `system/fvOptions` file unless it is empty after removal.
- Do not modify the block's internal entries (e.g., cellZone name) to match a different cellZone without explicit user instruction.

## MCP Tool Guidance

- `inspect_openfoam_dict` to read fvOptions structure.
- `remove_dictionary_block` with `block_name` set to the exact block name (e.g., `porosity1`).
- `validate_case_static` after removal to ensure the case is still valid.

## Repair/Setup Plan Requirements

1. Confirm the mesh has no cellZones or the specific cellZone is missing.
2. Identify fvOptions blocks that depend on the missing cellZone.
3. Remove each such block.
4. Run `validate_case_static`.

## Validation Requirements

- After removal, `validate_case_static` must pass with no findings.

## Evidence And Limits

- Evidence from a backward-facing step setup where the reference simpleCar case had a `porosity1` block that referenced a cellZone not present in the BFS mesh. Removal of that block allowed the solver to run successfully.
- This skill is limited to blocks that require a cellZone; it does not address other fvOptions issues like source terms or explicit set entries.
- The skill assumes the missing cellZone is not needed for the physics of the new case. If the user intends to use the cellZone, they should provide a mesh with the required cellZone.
