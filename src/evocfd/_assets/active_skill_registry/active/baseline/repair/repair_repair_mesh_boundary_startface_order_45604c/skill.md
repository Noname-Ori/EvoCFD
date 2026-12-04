## Purpose

Fix the `mesh_boundary_startface_order` fatal validation error by reordering the patches in `constant/polyMesh/boundary` so that `startFace` values are strictly increasing. This error can cause OpenFOAM to report patch-face inconsistency and may prevent solver execution.

## Typical Symptoms

- `validate_case_static` returns a finding of type `mesh_boundary_startface_order` with severity `fatal`.
- The diagnostic shows the original patch order with non-sequential `startFace` values and a sorted order that corrects the problem.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. If the finding `mesh_boundary_startface_order` appears, examine the `evidence.original_order` and `evidence.sorted_order`.
3. Verify that the sorted order has `startFace` values in ascending order and that all patch names and face counts are preserved.
4. Confirm that no other mesh-boundary issues exist (e.g., missing patches, zero faces).

## Relevant Files

- `constant/polyMesh/boundary` – the binary polyMesh boundary file that must be reordered.
- `constant/polyMesh/boundary.bak` – backup created by the repair tool (if available).

## Allowed Modification Scope

- Only the ordering of patch blocks inside `constant/polyMesh/boundary` may be changed; patch names, types, face counts, and startFace values must remain identical to the sorted order shown in the diagnostic.
- No other files should be altered.

## Forbidden Actions

- Do not manually edit `constant/polyMesh/boundary` without using the dedicated sort tool or a validated procedure.
- Do not remove or rename patches.
- Do not proceed to solver execution while the error persists.

## MCP Tool Guidance

- The recommended tool is `sort_poly_mesh_boundary_by_start_face`. If this tool is available, call it with the case path and then re-run `validate_case_static` to confirm success.
- If the tool is not available, ask the user to reorder the boundary file using the provided sorted order from the diagnostic, or to provide a tool that can perform the sort.
- After the sort, it is safe to call `reconcile_boundary_fields` with `apply_missing=true` to ensure zero-directory fields still match the mesh patches, but the trace shows this step is not needed when the ordering is the only change.

## Repair/Setup Plan Requirements

1. Detect the error via `validate_case_static`.
2. If the error is present, obtain the sorted order from the diagnostic.
3. Apply the sort using the appropriate tool.
4. Re-validate with `validate_case_static`; the error must be absent.
5. (Optional) Run `reconcile_boundary_fields` to guard against any field-patch mismatch (usually no change).

## Validation Requirements

- `validate_case_static` must return zero findings of type `mesh_boundary_startface_order`.
- No new mesh-related errors are introduced.

## Evidence And Limits

- This skill is derived from a successful repair on the 2DWMH case where the original order `[bottom, front, back, inlet, outlet, top]` had non-sequential startFace values and the sorted order `[back, bottom, front, inlet, outlet, top]` fixed the issue.
- The repair is safe as long as the sorted order matches the diagnostic.
- The skill is classified as guidance because the required tool `sort_poly_mesh_boundary_by_start_face` is not in the default MCP tool set; the agent must request it or fall back to user assistance.
