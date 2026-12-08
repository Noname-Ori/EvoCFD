## Purpose

Repair zero field boundaryField files that are missing mesh patches, typically because the patches were misnamed during setup (e.g., `bottom_wall` instead of `bottom`).

## Typical Symptoms

- `validate_case_static` reports `boundary_field_inconsistent` with `missing_patches` for one or more zero field files (e.g., `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut`).
- The missing patches are usually wall patches that were written with a different name or omitted.

## Diagnostic Checklist

1. Run `validate_case_static` to obtain the list of field files and missing patches.
2. Confirm that the mesh indeed contains the missing patches (e.g., `bottom`, `top`) by inspecting `constant/polyMesh/boundary` or using `inspect_mesh_boundary`.
3. Ensure that the missing patches are not of a type that requires special handling (e.g., `empty` or `cyclic`). For simple wall patches, the default addition is safe.

## Relevant Files

- Any file under `0/` that is listed in the validation findings.

## Allowed Modification Scope

- Only the boundaryField entries of the affected zero field files.
- The `reconcile_boundary_fields` tool adds missing patches with appropriate wall boundary conditions (e.g., `noSlip` for velocity, `zeroGradient` for pressure and turbulence quantities).

## Forbidden Actions

- Do not manually rewrite the entire field file.
- Do not modify `constant/polyMesh/boundary`.
- Do not delete existing patches that are already present.

## MCP Tool Guidance

- Use `reconcile_boundary_fields` with `apply_missing=true`.
- Provide the `field_paths` parameter as a list of the specific field files that have missing patches, extracted from the `validate_case_static` findings.
- After the call, run `validate_case_static` again to verify the repair.

## Repair/Setup Plan Requirements

1. From the `validate_case_static` findings, collect all `file` paths that have `missing_patches`.
2. Call `reconcile_boundary_fields` with `case_path`, `field_paths` set to the collected list, and `apply_missing=true`.
3. Call `validate_case_static` to confirm no remaining `boundary_field_inconsistent` errors.

## Validation Requirements

- `validate_case_static` must return no `boundary_field_inconsistent` findings.
- If new warnings or errors appear, investigate before proceeding.

## Evidence And Limits

- This skill is supported by a successful repair in a backward-facing step case where `bottom` and `top` wall patches were missing from all zero field files.
- The `reconcile_boundary_fields` tool reliably adds missing patches and infers suitable boundary conditions from the patch type.
- The skill should not be used for complex patch types (e.g., `cyclicAMI` or `mapped`) without additional validation.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_boundary_inconsistency_reconcile_b56d96-cc974995`

# Repair: Reconcile Boundary Fields

## Purpose
Automatically repair boundary field inconsistencies (missing patches, extra patches, type mismatches) by reconciling all field files with the mesh boundary. This is especially critical when the mesh contains `empty` patches (e.g., 2D cases) and the field files incorrectly use `zeroGradient` or `calculated` instead of `empty`.

## Typical Symptoms
- `validate_case_static` returns fatal findings:
  - `boundary_field_inconsistent`: field is missing mesh patches or contains extra patches.
  - `boundary_patch_type_mismatch`: field patch type does not match the mesh patch type (e.g., `empty` patch expects `empty` type, but field has `zeroGradient`).
- The solver may fail to start or produce incorrect results.

## Diagnostic Checklist
1. Run `validate_case_static` on the case.
2. Identify findings of type `boundary_field_inconsistent` or `boundary_patch_type_mismatch`.
3. Note the files involved (usually all `0/*` field files).
4. If the mesh has `empty` patches (common in 2D), ensure those patches are not assigned `zeroGradient` or `calculated`.

## Relevant Files
- All field files in `0/` (e.g., `0/U`, `0/p`, `0/k`, `0/epsilon`, `0/nut`).
- Mesh boundary file: `constant/polyMesh/boundary`.

## Allowed Modification Scope
- Use `reconcile_boundary_fields` with `apply_missing=true` to add missing patches, remove extra ones, and correct type mismatches.
- Do not modify the mesh or system files.

## Forbidden Actions
- Editing individual patch entries in field files manually.
- Deleting fields or creating new ones without explicit user approval.

## MCP Tool Guidance
- **inspect_case**: optional, to list existing field files.
- **reconcile_boundary_fields**: primary tool. Provide `field_paths` list of all field files (e.g., `["0/U", "0/p", "0/k", "0/epsilon", "0/nut"]`) and `apply_missing=true`.
- **validate_case_static**: after repair, to confirm resolution.

## Repair/Setup Plan Requirements
1. (Optional) Use `inspect_case` to identify all field files in `0/`.
2. Call `reconcile_boundary_fields` with `field_paths` set to the list of all discovered field files and `apply_missing=true`.
3. Call `validate_case_static` to verify no boundary findings remain.

## Validation Requirements
- `validate_case_static` must return zero findings related to boundary field inconsistencies.

## Evidence And Limits
- This skill is derived from a successful repair in a 2D mixing layer case (2DML) where `0/U` was missing all patches, and `0/epsilon`, `0/k`, `0/nut`, `0/p` had type mismatches on `empty` patches (`front`, `back`).
- The tool `reconcile_boundary_fields` is safe to replay; it does not overwrite intentional patch settings unless they conflict with the mesh.
- The skill is applicable only when the mesh boundary is already correct and the field files are the only source of inconsistency.
- If the mesh itself is wrong, this skill will not fix it; separate mesh repair is required.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_missing_boundary_patches_reconcile_e39af6-3efc3f7b`

## Purpose

Repair zero-field boundary files when static validation detects missing mesh patches in the boundaryField. The skill uses the `reconcile_boundary_fields` tool with `apply_missing=true` to automatically add the missing patches with appropriate boundary condition types derived from the mesh patch type.

## Typical Symptoms

- `validate_case_static` returns `boundary_field_inconsistent` findings with severity `fatal`.
- The diagnostic message includes "field is missing mesh patches: <patch_name>".
- The `missing_patches` list in the evidence names one or more patches that exist in the mesh but are absent from the field's boundaryField.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. Extract all findings with type `boundary_field_inconsistent` and a non-empty `missing_patches` evidence.
3. Collect the set of affected field file paths (e.g., `0/U`, `0/p`, `0/k`, `0/omega`, `0/nut`).
4. Optionally inspect the mesh boundary with `inspect_mesh_boundary` to confirm the patch names, types, and nFaces.

## Relevant Files

- The affected zero-field files listed in the static validation diagnostics (e.g., `0/U`, `0/p`, `0/k`, `0/omega`, `0/nut`).
- `constant/polyMesh/boundary` (read by `inspect_mesh_boundary`, not edited).

## Allowed Modification Scope

- Only the boundaryField of the field files listed in the missing-patches diagnostics.
- The `reconcile_boundary_fields` tool will append new patch blocks with correct boundary condition types for the missing patches.
- No other dictionary entries or internal fields are changed.

## Forbidden Actions

- Do not manually write or edit field files to add missing patches; use `reconcile_boundary_fields`.
- Do not delete or rename existing patches unless they are genuinely extra and cause a separate error.
- Do not modify constant/polyMesh/boundary.

## MCP Tool Guidance

- **reconcile_boundary_fields**: The primary repair tool. Call it with `case_path` set to the case directory, `field_paths` set to the list of relative file paths from the diagnostics, and `apply_missing` set to `true`. The tool will compute appropriate boundary conditions for each missing patch based on the field type (vector/scalar) and the mesh patch type (wall, patch, empty, etc.).
- **validate_case_static**: Run after the repair to confirm that all boundary_field_inconsistent findings are resolved.
- **inspect_mesh_boundary**: Use to confirm the mesh patch names and types, but not required for the repair itself.

## Repair/Setup Plan Requirements

1. Identify all field files with `missing_patches` evidence from the static validation output.
2. Call `reconcile_boundary_fields` with those file paths and `apply_missing: true`.
3. If the tool reports success, call `validate_case_static` again.
4. If any boundary_field_inconsistent findings remain, inspect the remaining diagnostics and follow the appropriate skill (e.g., extra-patch repair).

## Validation Requirements

- After repair, `validate_case_static` must pass with no `boundary_field_inconsistent` findings.
- The field files must be readable and contain all required mesh patches.
- The boundary condition types applied by the tool must be consistent with the solver and physics (e.g., `noSlip` for velocity on walls, `zeroGradient` for pressure and turbulence variables on walls).

## Evidence And Limits

- This skill is derived from a successful repair in the `2DANW` case where the mesh had a `wing` wall patch missing from five zero-field files. The repair used `reconcile_boundary_fields` with `apply_missing=true` and passed static validation.
- The skill is safe to replay when static validation reports missing mesh patches. It does not alter existing patch entries or internal field values.
- The skill does not handle extra patches that are not in the mesh; those require separate diagnosis and repair.
- The automatic boundary condition types are based on OpenFOAM heuristics and may need manual adjustment for specialised physics, but the static validation will still pass.
