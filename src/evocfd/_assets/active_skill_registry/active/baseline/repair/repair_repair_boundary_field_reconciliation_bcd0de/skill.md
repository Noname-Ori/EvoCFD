## Purpose

Repair boundary field inconsistencies in OpenFOAM zero-directory field files (0/U, 0/p, 0/k, etc.) that are detected by `validate_case_static`. Typical issues include missing mesh patches in the field's `boundaryField` and patch type mismatches (e.g., a field patch assigned `symmetry` but the mesh patch is `patch`).

## Typical Symptoms

- `validate_case_static` reports `boundary_field_inconsistent` with missing patches such as `bottom`, `center`.
- `validate_case_static` reports `boundary_patch_type_mismatch` where a field patch type does not match the expected constraint type for the mesh patch.
- The solver may fail at startup due to incomplete boundary conditions.

## Diagnostic Checklist

1. Run `validate_case_static` and inspect the findings.
2. Identify all field files that have `boundary_field_inconsistent` or `boundary_patch_type_mismatch`.
3. Confirm that the mesh boundary file (`constant/polyMesh/boundary`) is present and valid.

## Relevant Files

- `constant/polyMesh/boundary` – mesh patch definitions.
- Affected field files in `0/` (e.g., `0/U`, `0/epsilon`, `0/k`, `0/nut`, `0/p`).

## Allowed Modification Scope

- Use `reconcile_boundary_fields` to add missing patches and correct type mismatches.
- Do not modify mesh files or dictionary files unrelated to boundary fields.

## Forbidden Actions

- Do not manually edit boundaryField entries without using `reconcile_boundary_fields`.
- Do not skip `infer_patch_roles` before reconciliation.
- Do not overwrite the entire field file; use targeted tools.

## MCP Tool Guidance

- `infer_patch_roles`: Run first to determine patch roles (wall, inlet, outlet, symmetry, empty) based on mesh patch names and types.
- `reconcile_boundary_fields`: Run with `apply_missing=true` and `field_paths` set to the list of affected field files. This tool will add missing patches and adjust type mismatches.
- `validate_case_static`: Run after reconciliation to confirm the repair.

## Repair/Setup Plan Requirements

1. If `validate_case_static` shows boundary inconsistencies, execute `infer_patch_roles` on the case to obtain role assignments.
2. For each affected field file, call `reconcile_boundary_fields` with `apply_missing=true` and that field's relative path.
3. Run `validate_case_static` again; if no fatal findings, the repair is complete.

## Validation Requirements

- After reconciliation, `validate_case_static` must return no findings of type `boundary_field_inconsistent` or `boundary_patch_type_mismatch`.
- If residual inconsistencies remain, investigate mesh boundary file and field file content manually; do not iterate blindly.

## Evidence And Limits

- This skill is derived from a successful repair of a 2D zero-pressure-gradient flat plate case with simple mesh patches (inlet, outlet, top, bottom, center, front, back).
- It resolved missing patches (`bottom`, `center`) and a type mismatch where `top` was assigned `symmetry` but the mesh patch type was `patch`.
- The skill is safe for any case where mesh boundary patches are known and field files are incomplete; it should not be used when the mesh itself is suspected to be corrupted.
- The skill does not change physical boundary values; it only ensures structural consistency between mesh and field boundary definitions.

## Merged Candidate Evidence

Source proposal: `proposal-repair_boundary_field_inconsistent_0a30e5-15da4fdb`

# Repair Boundary Field Inconsistent 0A30E5

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_reconcile_boundary_fields_to_mesh_46aba6-fd68e8e6`

## Purpose
Align zero field boundaryField patches with the mesh by adding missing patches, removing extra ones, and correcting type mismatches, using the reconcile_boundary_fields tool with apply_missing=true.

## Typical Symptoms
- Static validation (validate_case_static) fails with boundary_field_inconsistent or boundary_patch_type_mismatch.
- Findings such as "field contains patches not present in mesh", "field is missing mesh patches", or "mesh patch X has type Y, but field patch uses type Z".
- Common when zero field files were copied from a reference case with a different mesh.

## Diagnostic Checklist
1. Run validate_case_static and inspect the findings.
2. Identify which zero field files (0/U, 0/p, 0/k, etc.) contain boundary inconsistencies.
3. Use inspect_mesh_boundary to confirm the actual mesh patch names and types.
4. Note the specific fields that need reconciliation.

## Relevant Files
- All zero field files under case_path/0/ that contain boundaryField entries.
- constant/polyMesh/boundary (mesh patch list).

## Allowed Modification Scope
- Only the boundaryField section of zero field files.
- The reconcile_boundary_fields tool will:
  - Remove any patch entries that do not exist in the mesh.
  - Add missing patches with appropriate default types (e.g., empty for empty, zeroGradient for generic, noSlip for walls).
  - Correct type mismatches when the mesh patch type is empty.

## Forbidden Actions
- Do not manually edit field files to fix boundary inconsistencies.
- Do not change the mesh.
- Do not modify internalField or other dictionary entries.

## MCP Tool Guidance
- reconcile_boundary_fields: Required. Call with case_path and apply_missing=true. Provide field_paths as a list of the zero field files that showed inconsistencies. The tool will automatically reconcile all patches.
  Example: reconcile_boundary_fields(case_path="$case_path", field_paths=["0/U", "0/p", "0/k", "0/epsilon", "0/nut"], apply_missing=true)
- validate_case_static: Must be run before and after the repair to confirm the fix.
- inspect_mesh_boundary: Useful to confirm patch names and types before reconciliation.

## Repair/Setup Plan Requirements
1. Ensure the mesh boundary is known.
2. Run validate_case_static to obtain the list of inconsistent fields.
3. Collect the field paths (relative to case_path) of all affected zero field files.
4. Call reconcile_boundary_fields with those field_paths and apply_missing=true.
5. Re-run validate_case_static to verify no boundary-field findings remain.

## Validation Requirements
- After reconciliation, validate_case_static must return zero findings related to boundary fields.
- No solver execution is required to validate this fix.

## Evidence And Limits
- Evidence: In the Delville 2D mixing layer case, the mesh had patches back(empty), bottom(wall), front(empty), inlet1(patch), inlet2(patch), innerWall(wall), outlet(patch), top(wall). The zero field files contained extra patches like "(body|upperWall|lowerWall)", "frontAndBack", "inlet", and missing patches like back, bottom, front, inlet1, etc. reconcile_boundary_fields with apply_missing=true automatically added the missing patches with appropriate default types (empty for empty, noSlip for walls, zeroGradient for others) and removed the extras. Subsequent validate_case_static passed.
- Limits: The tool assigns default boundary types (zeroGradient for most, noSlip for walls, empty for empty). It does not set physical values (e.g., inlet velocity). After this repair, the case will be structurally consistent; the user must review and adjust boundary conditions for physical correctness. This skill is a generic first-aid step and should be followed by boundary condition setup if needed.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_reconciliation_ac4cf6-27bbb537`

## Purpose

Repair boundary field mismatches and missing patches by reconciling all field `boundaryField` entries against the mesh boundary.

## Typical Symptoms

- `validate_case_static` reports `boundary_patch_type_mismatch` (e.g., `empty` patch expects `empty` type but field uses `zeroGradient`)
- `boundary_field_inconsistent` (missing mesh patches or extra patches not in mesh)
- Solver may fail to start or produce incorrect boundary-driven results.

## Diagnostic Checklist

1. Run `validate_case_static` to identify exact mismatches and missing patches.
2. Use `inspect_mesh_boundary` to confirm mesh patch types and names.
3. Optionally run `infer_patch_roles` for role mapping.

## Relevant Files

- `0/U`, `0/p`, `0/epsilon`, `0/k`, `0/nut`, and any other field files in `0/`.
- `constant/polyMesh/boundary` (mesh reference, not editable).

## Allowed Modification Scope

- Add missing patches to field `boundaryField` with correct type based on mesh patch type.
- Correct type mismatches (e.g., replace `zeroGradient` with `empty` for empty patches).
- Remove extra patches that are not present in the mesh.

## Forbidden Actions

- Do not edit `constant/polyMesh/boundary` or any mesh file.
- Do not delete field files.
- Do not change solver numerics or physical model parameters.

## MCP Tool Guidance

- `infer_patch_roles`: provides role hints for each patch; may be used but not strictly required.
- `reconcile_boundary_fields`: the primary tool. When called with `apply_missing=true`, it automatically adds missing patches and corrects type mismatches. It accepts a list of field paths; if omitted, it defaults to all fields in `0/`.
- `validate_case_static`: used before and after repair to confirm resolution.

## Repair/Setup Plan Requirements

1. (Optional) Call `infer_patch_roles` for context.
2. Call `reconcile_boundary_fields` with `apply_missing=true` and the field paths of interest.
3. Call `validate_case_static` to verify no remaining boundary findings.

If the repair fails (static validation still shows boundary errors), investigate whether the mesh itself has been modified or fields are corrupted, and fall back to manual inspection.

## Validation Requirements

- After repair, `validate_case_static` must return zero fatal findings related to boundary conditions.
- The solver should start without immediate boundary-related fatal errors.

## Evidence And Limits

- Evidence from a successful repair of a simpleFoam RANS case with missing `empty` and `symmetryPlane` patches and type mismatches on `0/p`.
- The repair works when the mesh boundary is well-defined and field files exist.
- It does not handle cases where the mesh itself is missing patches or has conflicting types; those require manual mesh intervention.
- The plan is safe to replay on other cases with similar boundary mismatches, as the tool only reconciles field patches to mesh, preserving existing correct entries.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_reconciliation_8278d8-aef0d600`

## Purpose
Reconcile boundary field patches for common turbulence fields (epsilon, k, nut) with the mesh boundary when static validation detects boundary_patch_type_mismatch or missing/extra patches. Uses the reconcile_boundary_fields tool to automatically align field boundary patches with mesh patch types.

## Typical Symptoms
- validate_case_static reports boundary_patch_type_mismatch for fields 0/epsilon, 0/k, 0/nut.
- Findings may include extra patches not present in mesh (e.g., body, upperWall, lowerWall, frontAndBack) and type mismatches (e.g., symmetry patches using zeroGradient instead of symmetry; empty patches using zeroGradient or calculated instead of empty).

## Diagnostic Checklist
1. Run inspect_mesh_boundary to verify mesh patch names and types.
2. Run validate_case_static to confirm boundary_patch_type_mismatch findings.
3. Ensure the problematic fields are 0/epsilon, 0/k, 0/nut.
4. Check that no critical user-defined non-uniform boundary values are present that would be lost by a full re-synchronization.

## Relevant Files
- 0/epsilon
- 0/k
- 0/nut
- constant/polyMesh/boundary

## Allowed Modification Scope
- The reconcile_boundary_fields tool will rewrite the boundaryField of the specified fields, removing extra patches, adding missing patches, and setting correct types based on the mesh.

## Forbidden Actions
- Do not manually edit individual patch entries with patch_boundary_field before reconciliation.
- Do not remove the entire field file.
- Do not modify mesh files.

## MCP Tool Guidance
- reconcile_boundary_fields: use with field_paths = ["0/epsilon", "0/k", "0/nut"] and apply_missing = true. This tool handles all patch correction automatically.
- validate_case_static: run after reconciliation to confirm no remaining boundary errors.

## Repair/Setup Plan Requirements
- The repair plan is a macro tool plan: call reconcile_boundary_fields then validate_case_static.
- No manual edits are needed.

## Validation Requirements
- After repair, validate_case_static must show zero boundary_patch_type_mismatch findings.
- Optionally, inspect the field files to verify patch types (empty, symmetry, zeroGradient for walls, etc.).

## Evidence And Limits
- This skill is based on a successful repair trace for BFSTMR case where epsilon, k, nut had mismatches on empty and symmetry patches.
- It is safe to replay when the mesh has standard patch types (empty, symmetry, wall, patch) and field files contain default boundaryField entries.
- If the field files contain complex non-uniform boundary conditions, the tool may overwrite them; in that case, skip or ask.
- The skill does not fix errors in U, p, or other fields; it is specific to epsilon, k, nut.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_reconcile_zero_boundary_fields_543e0a-e2bbf141`

## Purpose

Reconcile boundary field patches in 0/ field files (e.g., 0/epsilon, 0/k, 0/nut) with the mesh boundary after static validation detects mismatches such as empty patches assigned zeroGradient or calculated, or extra patches not present in the mesh.

## Typical Symptoms

- validate_case_static reports boundary_patch_type_mismatch for empty patches (front/back) where field files use zeroGradient, calculated, or other non-empty types.
- boundary_field_inconsistent warnings about extra patches like (body|upperWall|lowerWall), frontAndBack, or inlet that do not exist in the mesh.

## Diagnostic Checklist

1. Run `validate_case_static` and inspect findings for boundary_patch_type_mismatch and boundary_field_inconsistent.
2. If findings exist, check the mesh boundary with `inspect_mesh_boundary` to confirm patch types.
3. Use `reconcile_boundary_fields` with `apply_missing=true` to automatically add missing patches and fix type mismatches.

## Relevant Files

- 0/epsilon, 0/k, 0/nut (and any other 0/ field files with boundaryField inconsistencies)
- constant/polyMesh/boundary (for mesh patch definitions)

## Allowed Modification Scope

- Only modify boundaryField entries in 0/ field files via `reconcile_boundary_fields`. Do not modify mesh files.

## Forbidden Actions

- Do not manually edit 0/ field files except through the provided MCP tools.
- Do not modify constant/polyMesh files.

## MCP Tool Guidance

- `reconcile_boundary_fields`: Call with `apply_missing=true` to automatically detect and fix mismatches.
- `validate_case_static`: Re-run after the fix to confirm no new errors.

## Repair/Setup Plan Requirements

- Execute the tool_plan: `reconcile_boundary_fields` then `validate_case_static`.
- If `validate_case_static` still reports boundary mismatches, inspect the specific file and patch differences and consider manual patch adjustments.

## Validation Requirements

- After repair, `validate_case_static` must return no boundary_patch_type_mismatch or boundary_field_inconsistent findings.

## Evidence And Limits

- This skill is based on a successful repair of 0/epsilon, 0/k, and 0/nut for a simpleFoam case with empty patches front/back and extra patches from a previous mesh.
- The skill applies to any 0/ field file that has boundary mismatches with the mesh.
- It does not set field values (e.g., inlet velocities) which must be set separately.
- The skill is safe to use as a macro tool plan because the reconcile_boundary_fields tool only adds missing patches and corrects type mismatches based on the mesh, without altering other entries.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_reconciliation_570f11-7a0c9cf1`

## Purpose

Reconcile the boundaryField of all 0/ field files with the actual mesh patches from constant/polyMesh/boundary. This skill addresses static validation failures such as missing mesh patches and patch type mismatches (e.g., empty patches set to 'calculated' instead of 'empty').

## Typical Symptoms

- validate_case_static returns fatal findings: boundary_field_inconsistent (missing patches: wing) or boundary_patch_type_mismatch (mesh patch type empty vs field patch type calculated).
- The case is a steady incompressible RANS simulation with simpleFoam.
- The mesh contains patches like wing (wall), inlet (patch), outlet (patch), front/back (empty).

## Diagnostic Checklist

1. Run inspect_mesh_boundary to obtain the list of patch names and their types.
2. Run inspect_case to see which zero files exist (U, k, omega, nut, p, etc.).
3. If validate_case_static already reported specific findings, note the affected files and error types.

## Relevant Files

- 0/U, 0/k, 0/omega, 0/nut, 0/p (and any other 0/ field files with boundaryField).
- constant/polyMesh/boundary.

## Allowed Modification Scope

- Use reconcile_boundary_fields to add missing patches and, where supported, correct patch type mismatches. The tool will preserve existing valid entries.
- Do not edit the mesh files.

## Forbidden Actions

- Do not manually write or patch boundaryField entries; always use reconcile_boundary_fields.
- Do not delete the 0/ directory or its files.

## MCP Tool Guidance

- reconcile_boundary_fields: call with case_path, field_paths set to all 0/ field files that have boundaryField issues, and apply_missing=true. If the tool supports apply_type_mismatches, set it to true as well.
- validate_case_static: run after reconciliation to verify the fix.

## Repair/Setup Plan Requirements

1. Determine the list of affected 0/ field files from the static validation report.
2. Call reconcile_boundary_fields with those field_paths and apply_missing=true.
3. Call validate_case_static. If no fatal errors remain, the repair is successful.

## Validation Requirements

- validate_case_static must report no fatal boundary_field_inconsistent or boundary_patch_type_mismatch findings.
- Warnings about extra patches (e.g., topAndBottom) are acceptable and do not need to be removed.

## Evidence And Limits

- This skill is derived from a successful repair in a 2D steady RANS simpleFoam case where the mesh had patches: back, front, inlet, outlet, wing. The field files were missing the 'wing' patch and had 'topAndBottom' extra patches. The reconcile_boundary_fields tool added the missing patches and fixed type mismatches, after which the solver completed without fatal errors.
- The skill is reusable for any OpenFOAM case with boundary field inconsistencies, provided the mesh boundary is accessible.
- It does not handle severe mesh corruption or missing mesh files.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_reconciliation_176db4-237ae50f`

## Purpose

Reconcile the boundary patches of one or more OpenFOAM field files (0/*) with the actual mesh boundary, fixing any mismatched patch types or missing patches. This resolves static validation errors such as `boundary_field_inconsistent` and `boundary_patch_type_mismatch` without requiring manual patch editing.

## Typical Symptoms

- `validate_case_static` reports `boundary_patch_type_mismatch` (e.g., a mesh patch of type `empty` has a field patch of type `calculated`).
- `validate_case_static` reports `boundary_field_inconsistent`: extra patches in the field file that do not exist in the mesh, or missing patches that are present in the mesh but absent in the field.
- The solver may fail to start or produce incorrect boundary conditions.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. Examine the diagnostics for `boundary_field_inconsistent` or `boundary_patch_type_mismatch` findings.
3. For each affected field file, note the exact relative path (e.g., `0/nut`, `0/p`, `0/U`).
4. Do not edit the field file manually; the reconciliation tool will handle it.

## Relevant Files

- Any field file under `0/` that is flagged by `validate_case_static`.

## Allowed Modification Scope

- Only the `boundaryField` dictionary of the affected field files.
- The `reconcile_boundary_fields` tool may add missing patches, remove extra patches, and correct patch types to match the mesh boundary.
- Internal field values are not modified.

## Forbidden Actions

- Do not manually edit `boundaryField` with text replacements or by writing whole files.
- Do not modify `constant/polyMesh/boundary` or mesh files.
- Do not add or remove field files without evidence.

## MCP Tool Guidance

Use `reconcile_boundary_fields` with `apply_missing=true` and `field_paths` set to the list of affected field files. The tool will automatically:
- Add missing patches with the correct type inferred from the mesh (e.g., `empty` for `front`/`back`; `zeroGradient` or `calculated` for other patches as appropriate).
- Remove extra patches that are not in the mesh.
- Correct type mismatches.

After reconciliation, run `validate_case_static` again to confirm all boundary errors are resolved.

## Repair/Setup Plan Requirements

1. Identify the field files with boundary errors from the static validation output.
2. Call `reconcile_boundary_fields` with `case_path` and `field_paths` containing the relative paths of those fields.
3. Call `validate_case_static` to verify the fix.

## Validation Requirements

- `validate_case_static` must return no `boundary_field_inconsistent` or `boundary_patch_type_mismatch` findings.
- The solver is not required to run as part of this skill; further validation occurs in subsequent steps.

## Evidence And Limits

This skill is based on a successful repair in the `delville_2D_mixing_layer` case, where `0/nut` had extra patches (`(body|upperWall|lowerWall)`, `frontAndBack`) and type mismatches for `front` and `back` (mesh `empty` vs field `calculated`). Reconciliation with `apply_missing=true` fixed all issues. The skill is applicable to any field file with similar boundary errors, but it does not guarantee physical correctness of the resulting boundary values; that must be verified by the user or by downstream solver checks.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_mismatch_empty_b05802-30ec1100`

## Purpose
Automatically repair boundary patch type mismatches in zero-directory field files (epsilon, k, nut) when the mesh contains empty patches but the field files assign incorrect types such as zeroGradient or calculated. The reconcile_boundary_fields tool aligns each field's boundaryField with the mesh boundary, correcting type errors and adding any missing patches.

## Typical Symptoms
- validate_case_static reports `boundary_patch_type_mismatch` for file 0/epsilon, 0/k, or 0/nut.
- The mesh patch `back` or `front` has type `empty`, but the field assigns `zeroGradient` or `calculated`.
- The solver may fail to start or produce incorrect boundary conditions.

## Diagnostic Checklist
1. Run `validate_case_static` and inspect findings.
2. Identify all field files with `boundary_patch_type_mismatch` errors.
3. Confirm that the mesh boundary file exists and the mismatched mesh patches are indeed of type `empty`.
4. Ensure the field files are writable and have a standard `boundaryField` section.

## Relevant Files
- `0/epsilon`, `0/k`, `0/nut` (the field files that show mismatches)
- `constant/polyMesh/boundary` (mesh boundary definition)

## Allowed Modification Scope
- Only the `boundaryField` section of the identified field files may be modified.
- Modifications are performed exclusively by the `reconcile_boundary_fields` tool with `apply_missing=true`.
- No changes to the mesh, internalField, or other dictionary entries.

## Forbidden Actions
- Do not manually edit or replace field files.
- Do not delete field files.
- Do not modify mesh files.
- Do not apply reconcile_boundary_fields to field files that do not have reported mismatches.

## MCP Tool Guidance
- `validate_case_static`: run first to obtain the mismatch findings.
- `reconcile_boundary_fields`: call with `case_path`, `field_paths` set to the list of mismatched field files, and `apply_missing=true`. This tool will inspect the mesh, compare field patches, and apply the necessary corrections.

## Repair/Setup Plan Requirements
1. After receiving validate_case_static output with `boundary_patch_type_mismatch` for zero_field_files, extract the relative paths of the offending field files.
2. Call `reconcile_boundary_fields` with `field_paths` containing those paths and `apply_missing=true`.
3. Do not run the solver until the reconciliation succeeds and subsequent validation is clean.

## Validation Requirements
- Run `validate_case_static` immediately after reconciliation.
- Verify that no `boundary_patch_type_mismatch` findings remain for the same field files.
- If new mismatches appear, repeat reconciliation for the newly affected files.

## Evidence And Limits
- Evidence: Segment e2e-tmr-2dwmh-20260623-batch052 shows that reconcile_boundary_fields corrected empty-patch type mismatches for epsilon, k, nut and validation passed.
- Limits: This skill is specific to boundary patch type mismatches caused by empty mesh patches. It does not address other boundary condition errors (e.g., missing physical conditions, incompatible field dimensions). It relies on the mesh boundary file being correct and complete.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_nut_empty_patch_mismatch_reconciliation_7fe426-fe14ce51`

## Purpose

Fix boundary type mismatches in the turbulent viscosity field (`0/nut`) when mesh patches of type `empty` (e.g., `front` and `back` in a 2D case) are incorrectly set to `calculated` instead of `empty`.

## Typical Symptoms

- `validate_case_static` reports `boundary_patch_type_mismatch` for `0/nut`:
  - Mesh patch `back` has type `empty`, but field patch uses type `calculated`; expected `empty`.
  - Mesh patch `front` has type `empty`, but field patch uses type `calculated`; expected `empty`.
- The case may also have extra or missing patches in `0/nut` relative to the mesh.

## Diagnostic Checklist

1. Run `validate_case_static` and inspect the findings.
2. Confirm that the affected file is `0/nut` and that the mismatched patches are of mesh type `empty`.
3. Verify that the solver is `simpleFoam` (or another incompressible RAS solver) and that the mesh is 2D (contains `empty` patches).

## Relevant Files

- `0/nut`
- `constant/polyMesh/boundary` (for patch type verification)

## Allowed Modification Scope

- Only the `boundaryField` of `0/nut` may be modified.
- The tool `reconcile_boundary_fields` will automatically add missing patches and update patch types to `empty` for `empty` mesh patches, and to `zeroGradient` for other non-`empty` patches.
- No other field files or system files may be altered by this skill.

## Forbidden Actions

- Do not manually edit `0/nut` or any other field file directly without using `reconcile_boundary_fields`.
- Do not change the `internalField` or the physical boundary conditions for inlet/wall patches.

## MCP Tool Guidance

- Use `reconcile_boundary_fields` with `field_paths=["0/nut"]` and `apply_missing=true`.
- After the repair, always run `validate_case_static` to confirm the fix.

## Repair/Setup Plan Requirements

1. The repair agent must have already executed `validate_case_static` and received the `boundary_patch_type_mismatch` findings.
2. The agent must confirm that the mismatches involve `empty` mesh patches and that the field is `nut`.
3. Apply the tool plan exactly as specified.

## Validation Requirements

- Run `validate_case_static` and ensure no `boundary_patch_type_mismatch` entries remain for `nut`.
- The solver may then be run; the repair does not affect solution convergence.

## Evidence And Limits

- This skill is derived from a successful repair in the Delville 2D mixing layer case (simpleFoam, kEpsilon). The mesh had `front` and `back` patches of type `empty`, but `0/nut` contained `calculated` for those patches, causing a fatal static validation error.
- The repair was performed by `reconcile_boundary_fields` and validated successfully.
- The skill is not applicable to meshes without `empty` patches or to fields other than `nut`.

## Merged Candidate Evidence

Source proposal: `proposal-repair_boundary_field_inconsistent_b4e930-c209ad89`

# Repair Boundary Field Inconsistent B4E930

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_boundary_field_inconsistent_e18c5f-5796cb18`

# Repair Boundary Field Inconsistent E18C5F

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_boundary_field_inconsistent_eebb0b-5295547f`

# Repair Boundary Field Inconsistent Eebb0B

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_reconciliation_macro_cf30f3-b45045a8`

## Purpose
Ensure that all 0/ boundary field files (U, p, epsilon, k, nut) have boundaryField patches that exactly match the mesh boundary patches, with correct patch types.

## Typical Symptoms
- validate_case_static reports boundary_patch_type_mismatch (e.g., an empty patch assigned zeroGradient instead of empty).
- validate_case_static reports boundary_field_inconsistent (missing mesh patches, extra patches not in the mesh).

## Diagnostic Checklist
1. Run validate_case_static on the case.
2. Examine the findings for boundary_field_inconsistent or boundary_patch_type_mismatch messages.
3. Confirm that the mesh boundary file (constant/polyMesh/boundary) is present and correct.

## Relevant Files
- 0/U
- 0/p
- 0/epsilon
- 0/k
- 0/nut
- constant/polyMesh/boundary

## Allowed Modification Scope
Only the boundaryField entries in the 0/ field files may be changed. Internal field values and mesh files are not to be modified.

## Forbidden Actions
- Do not edit mesh files.
- Do not change physical field values or add new patches unrelated to the mesh boundary.

## MCP Tool Guidance
- Use reconcile_boundary_fields with apply_missing=true and a list of the relevant field files. This tool automatically adds missing mesh patches and adjusts incorrect patch types to match the mesh.
- After reconciliation, run validate_case_static to confirm the fix.

## Repair/Setup Plan Requirements
- Execute reconcile_boundary_fields with the provided field_paths.
- Immediately follow with validate_case_static.

## Validation Requirements
- validate_case_static must return no fatal findings.
- The simpleFoam solver must run without boundary-related errors.

## Evidence And Limits
- Derived from the flat_plate_ZPG, simpleFoam case where boundary field inconsistencies were resolved by this exact tool sequence.
- The skill is limited to the fields U, p, epsilon, k, nut. If other fields exist, adjust the field_paths list accordingly.
- The skill assumes the mesh boundary is intact and that all meshed patches are known.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_field_type_mismatch_nut_b3c5d3-bab9310f`

## Purpose

Repair the `0/nut` field when `validate_case_static` detects `boundary_patch_type_mismatch` errors on empty patches. The skill uses `reconcile_boundary_fields` with `apply_missing=true` to automatically correct patch types and add missing patches, then validates the case.

## Typical Symptoms

- `validate_case_static` reports fatal errors like:
  - `mesh patch back has type empty, but field patch (front|back|topAndBottom|inlet|outlet) uses type calculated; expected empty`
  - `mesh patch front has type empty, but field patch (front|back|topAndBottom|inlet|outlet) uses type calculated; expected empty`
- The `0/nut` file exists but its `boundaryField` entries do not match the mesh boundary types.

## Diagnostic Checklist

1. Run `validate_case_static` and confirm the presence of `boundary_patch_type_mismatch` on `0/nut`.
2. Use `inspect_mesh_boundary` to verify that the mesh has empty patches (e.g., `front`, `back`).
3. Check that `0/nut` is present and is a valid field file.

## Relevant Files

- `0/nut` (the field whose boundaryField is repaired)
- `constant/polyMesh/boundary` (mesh definition, not modified)

## Allowed Modification Scope

- **Only** the `boundaryField` of `0/nut` may be modified.
- The tool `reconcile_boundary_fields` is the only allowed editor; it may change patch types and add missing patches.

## Forbidden Actions

- Do not manually edit `0/nut` outside of `reconcile_boundary_fields`.
- Do not modify other field files, system dictionaries, or the mesh.

## MCP Tool Guidance

- `reconcile_boundary_fields` with `apply_missing=true` will:
  - Change mismatched patch types (e.g., `calculated` on empty patches to `empty`).
  - Add missing patches to the boundaryField.
  - Suggest appropriate boundary types for non-empty patches (e.g., `zeroGradient` for inlet and outlet if they were `calculated` without a value).
- `validate_case_static` is used after repair to confirm no remaining static errors.

## Repair/Setup Plan Requirements

1. Call `reconcile_boundary_fields` with `case_path`, `field_paths` containing `0/nut`, and `apply_missing=true`.
2. Immediately call `validate_case_static` on the same case.

## Validation Requirements

- After the repair, `validate_case_static` must return an empty findings list.

## Evidence And Limits

- This skill is derived from a successful repair of a steady incompressible turbulent RANS case (simpleFoam) where `0/nut` had `calculated` type on `empty` patches.
- The tool may also change other non-empty patches (e.g., inlet, outlet) to `zeroGradient` if they lack a `value` entry; this is safe for `nut` in typical RANS setups.
- Do not apply this skill if the mismatch involves non-empty patches with different expected types (e.g., `wall` vs `calculated`); use a different repair.
- The skill is limited to the `nut` field; similar skills for other fields would require separate evidence.
