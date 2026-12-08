## Purpose
Reconcile the boundaryField of a field file (e.g., 0/T) against the mesh boundary patches. This ensures every mesh patch has a corresponding entry in the field's boundaryField and no extra patches are present, preventing static validation failures and solver startup errors.

## Typical Symptoms
- `validate_case_static` returns `boundary_field_inconsistent` with messages like "field is missing mesh patches: ..." or "field contains patches not present in mesh: ...".
- The error occurs for standard volume fields such as T, U, p, etc.

## Diagnostic Checklist
1. Run `validate_case_static` and note the list of missing and extra patches for each affected field.
2. Run `inspect_mesh_boundary` to confirm the full set of mesh patches and their types.
3. Verify the field file is a standard OpenFOAM field (contains a `boundaryField` block, not a utility like cellToRegion).

## Relevant Files
- `constant/polyMesh/boundary` – authoritative list of mesh patches.
- The field file(s) with the inconsistency (e.g., `0/T`).
- `0/cellToRegion` may appear as a warning; it is not a volume field and should be ignored for this repair.

## Allowed Modification Scope
- Only the boundaryField of the affected field file(s) may be modified.
- Missing patches may be added with type inferred from the mesh (e.g., `cyclicAMI`, `empty`, `wall`).
- Extra patches not present in the mesh may be removed.
- The internalField, dimensions, and FoamFile header must not be changed.

## Forbidden Actions
- Do not edit `constant/polyMesh/boundary`.
- Do not delete the field file.
- Do not modify the internalField or dimensions.

## MCP Tool Guidance
- `reconcile_boundary_fields` is the primary tool. Call it with `apply_missing=true` and `field_paths` containing the relative path of the inconsistent field (e.g., `["0/T"]`).
- After reconciliation, `validate_case_static` must be called to confirm the error is resolved.
- If `reconcile_boundary_fields` fails or is unavailable, the repair must be performed manually by editing the field file, but this is discouraged.

## Repair/Setup Plan Requirements
1. Obtain the list of field files that failed static validation with boundary_field_inconsistent.
2. For each such field that is a standard volume field, call `reconcile_boundary_fields` with `case_path`, `field_paths` set to that field, and `apply_missing=true`.
3. Call `validate_case_static` to verify the error is gone.
4. If `validate_case_static` still reports the same inconsistency, abort and ask for manual intervention.

## Validation Requirements
- `validate_case_static` must no longer report `boundary_field_inconsistent` for the repaired field.
- A warning about `0/cellToRegion` is acceptable and does not indicate failure.
- The solver must be able to start without errors related to boundary field mismatches.

## Evidence And Limits
- This skill is based on a successful repair of `0/T` in a `laplacianFoam` case with implicit AMI and multiple regions.
- It applies to any volume field file whose boundaryField is inconsistent with the mesh.
- It does not create new field files; it only synchronises an existing field's boundary patches.
- The skill assumes the mesh boundary file is correct and the field file is otherwise well-formed.
- If the field type is not a standard volume field (e.g., `cellToRegion`), this skill should be skipped.
