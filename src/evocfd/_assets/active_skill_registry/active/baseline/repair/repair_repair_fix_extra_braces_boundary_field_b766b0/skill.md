## Purpose

Fix a dictionary parse error in 0/ field files (p, U, k, epsilon, nut, etc.) caused by an extra pair of braces wrapping each patch sub-dictionary inside the `boundaryField` block. The OpenFOAM parser expects plain `patch { ... }` entries, not `{ patch { ... } }`.

## Typical Symptoms

- Solver throws `FOAM FATAL IO ERROR`
- Log message: `Found { but expected }`
- Error file: `0/p` (or any other field) at a line near the start of `boundaryField`
- Example tail: `file: 0/p at line 25.`

## Diagnostic Checklist

1. Run `analyze_solver_log` to confirm the error type and location.
2. Use `read_openfoam_file` to inspect the content of the reported field file (and all other field files in `0/`).
3. Look for a pattern like:
```
boundaryField
{
    {
        type            fixedValue;
        ...
    }
    {
        type            zeroGradient;
        ...
    }
}
```
   The extra braces around each patch are the problem.
4. Verify that the mesh boundary patches match the intended patch names.

## Relevant Files

- `0/p`, `0/U`, `0/k`, `0/epsilon`, `0/nut` (and any other field files present)

## Allowed Modification Scope

- Remove the extra pair of braces from each patch block inside `boundaryField`.
- The corrected `boundaryField` block should look like:
```
boundaryField
{
    patchName
    {
        type            ...;
        value           ...;
    }
    ...
}
```
- All existing entries (type, value, Cmu, etc.) must be preserved exactly.
- Do not change the order of patches or any content.

## Forbidden Actions

- Do not alter `constant/polyMesh` or any system dictionary.
- Do not change boundary types, values, or dimensions.
- Do not add or remove patches.

## MCP Tool Guidance

- Use `read_openfoam_file` to read each field file.
- Use `write_openfoam_file` to overwrite the file with the corrected syntax.
- After writing, run `validate_case_static` to ensure no other issues.

## Repair/Setup Plan Requirements

1. Identify all `0/*` field files that contain the redundant braces.
2. For each file, read the content and construct a corrected version by removing the extra `{` and `}` that wrap each patch block.
3. Write the corrected file using `write_openfoam_file`.
4. Validate the case.

## Validation Requirements

- `validate_case_static` must pass without new dictionary errors.
- The solver should be able to read the field files without parse errors.

## Evidence And Limits

- This skill is derived from a successful repair on a `simpleFoam` case with incompressible, turbulent, steady RANS physics.
- The fix is purely syntactic; it does not depend on the physical values of the fields.
- If the file contains additional syntax errors beyond the extra braces, the skill may not fully resolve the issue.
- The skill does not create new field files; it only corrects existing ones.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_missing_freestream_value_pressure_05c826-f5b5af6a`

## Purpose
Fixes a fatal I/O error where a `freestreamPressure` boundary condition for pressure field `p` is missing the required `freestreamValue` entry. Adding this entry allows the solver to read the field and proceed.

## Typical Symptoms
- `simpleFoam` (or other incompressible solvers) exits with `FOAM FATAL IO ERROR`.
- The error message: `Required entry 'freestreamValue' missing in dictionary "0/p/boundaryField/<patch>"`.
- The `0/p` file contains a `freestreamPressure` type for a patch, but no `freestreamValue` keyword.

## Diagnostic Checklist
1. Inspect the solver log to confirm the exact error and the patch name (e.g., `top`).
2. Use `inspect_openfoam_dict` on `0/p` to read the `boundaryField` sub-dictionary.
3. Locate the patch block with `type freestreamPressure;`.
4. Verify that `freestreamValue` is not present in that block.

## Relevant Files
- `0/p`

## Allowed Modification Scope
- Only the identified patch block within `0/p/boundaryField`.
- The added entry should be `freestreamValue $internalField;` or `freestreamValue uniform <value>;` as appropriate. Default to `$internalField` unless the internal field is zero and a different reference value is required.

## Forbidden Actions
- Do not overwrite the entire `0/p` file.
- Do not modify other patch blocks, the `internalField`, or the `dimensions`.
- Do not change the patch type.

## MCP Tool Guidance
- Use `inspect_openfoam_dict` to examine the boundaryField.
- Use `patch_boundary_field` to replace the entire patch block with the corrected version, or `patch_dictionary_entry` if the entry is missing but the block structure is otherwise intact. Note: `patch_dictionary_entry` operates at the dictionary level, so to add an entry inside a patch block, prefer `patch_boundary_field` with the full corrected block.
- If the block is complex, read the current block text, insert the `freestreamValue` line, and write it back via `patch_boundary_field`.
- After patching, run `validate_case_static` to confirm no new parse errors.

## Repair/Setup Plan Requirements
1. Read the current `0/p` file.
2. Extract the patch block for the patch named in the error.
3. Add `freestreamValue $internalField;` (or a suitable value) inside the block, preserving indentation.
4. Apply the patch using `patch_boundary_field`.
5. Validate.

## Validation Requirements
- `validate_case_static` must pass with no new dictionary errors.
- The solver should be able to read `p` without fatal I/O errors.

## Evidence And Limits
- This skill is supported by the successful repair in trace `tmr-workflow-2dzp-005` where the missing `freestreamValue` was added to patch `top` of `0/p`.
- The skill applies to any incompressible solver that reads `p` with a `freestreamPressure` patch.
- It does not cover cases where the `freestreamPressure` type itself is inappropriate for the patch; that must be diagnosed separately.
- The value of `freestreamValue` should be consistent with the internal field; if the internal field is zero and the freestream pressure is non-zero, a different uniform value may be needed. In such cases, the skill should prompt the user for guidance.
