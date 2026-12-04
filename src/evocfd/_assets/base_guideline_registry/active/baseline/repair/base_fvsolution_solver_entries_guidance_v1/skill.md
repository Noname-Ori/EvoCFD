## Purpose
When fvSolution lacks solver entries, patch missing entries using the current 0 field files and residualControl evidence while preserving existing valid solver groups, regex entries, algorithm blocks, and reference-case style.

## Typical Symptoms
- No solver specified for field
- fvSolution missing solver entry
- validate_case_static reports `fvsolution_combined_solver_preconditioner_token`
- validate_case_static reports `fvsolution_solver_preconditioner_incompatible`
- validate_case_static reports `fvsolution_missing_turbulence_transport_solver`
- runtime fails first on p then later on U, k, epsilon, omega, alpha, or p_rgh

## Diagnostic Checklist
1. Inspect system/fvSolution.
2. List current 0 field names.
3. Inspect residualControl and solver-family expected fields.
4. Preserve existing solver groups and regex patterns when they parse.
5. If validation reports an invalid combined solver/preconditioner token or PCG/DILU incompatibility, call `normalize_fvsolution_solver_blocks` before free-form dictionary edits.
6. Patch only missing field entries or a minimal sub-block.
7. Prefer pRefCell/pRefValue for closed incompressible setups unless current dictionary or reference evidence uses pRefPoint.
8. Validate static structure.
9. For final-iteration solvers derived from a regex group, do not create an unquoted suffixed regex key such as `(k|epsilon)Final`. Either preserve a valid quoted regex that intentionally covers final names, or expand to concrete entries such as kFinal and epsilonFinal.

## Relevant Files
- system/fvSolution
- 0/*

## Allowed Modification Scope
May patch system/fvSolution solvers or related residualControl entries. Should not alter physical fields or mesh.

## Forbidden Actions
- Do not remove existing solver entries that are valid.
- Do not invent a solver family unrelated to the selected OpenFOAM solver.
- Do not patch only one field when evidence shows a group of fields is required.
- Do not rewrite the entire fvSolution file or solvers block if a single-entry patch is sufficient.
- Do not replace pRefCell with pRefPoint unless the solver/reference evidence requires point-based pressure reference.
- Do not generate unquoted regex-like dictionary keys when adding Final solver entries.

## MCP Tool Guidance
- Use inspect_openfoam_dict on system/fvSolution.
- Use read_openfoam_file or inspect_case to identify existing 0 fields.
- Use normalize_fvsolution_solver_blocks for `DILUPBiCGStab`, `DICPCG`, `FDICPCG`, or PCG with DILU findings.
- If validate_case_static reports `fvsolution_missing_turbulence_transport_solver`, call `normalize_turbulence_transport_numerics`; this only adds solver entries for required turbulence transport fields that already exist in 0/.
- Use patch_dictionary_entry for a missing solver entry when possible.
- Use patch_dictionary_block only for a minimal solvers sub-block when several related entries are absent and existing valid entries are preserved.

## Repair/Setup Plan Requirements
- Patch all clearly required missing fields in one coherent update.
- Use conservative OpenFOAM solver defaults from reference evidence or existing sibling entries.
- Keep existing algorithm controls unless a validation/runtime message names them.
- When a base solver is a regex group like `"(k|epsilon|R|nuTilda)"`, add concrete Final entries for the existing fields unless there is already a valid quoted regex covering those Final names.

## Validation Requirements
- validate_case_static should not report missing fvSolution solver entries or solver/preconditioner compatibility findings.

## Evidence And Limits
This skill is structural. Exact solver tolerances and linear solver choices should follow reference case, solver family, and existing dictionary style when available.
