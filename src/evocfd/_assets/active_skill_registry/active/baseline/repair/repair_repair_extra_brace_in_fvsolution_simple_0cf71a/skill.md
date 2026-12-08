## Purpose

Repair a dictionary parse error in system/fvSolution where the root cause is an extra opening brace (e.g. `{` duplicated on its own line) inside the SIMPLE block. This error manifests as a `FOAM FATAL IO ERROR` with the message `Found { but expected }` at or near the SIMPLE block.

## Typical Symptoms

- Solver fails immediately with a `FOAM FATAL IO ERROR`.
- Log snippet shows `Found { but expected }` and points to `system/fvSolution at line ...`.
- The error occurs before any iteration.

## Diagnostic Checklist

1. Use `analyze_solver_log` on the solver log to confirm the error type and location.
2. Inspect the SIMPLE block using `inspect_openfoam_dict` with `relative_path = "system/fvSolution"` and `block_name = "SIMPLE"`.
3. Look for an extra opening brace (e.g. a line containing only `{` immediately after the `SIMPLE` keyword, producing a double brace `{\n{`).

## Relevant Files

- `system/fvSolution` – the SIMPLE block needs correction.

## Allowed Modification Scope

- Only the SIMPLE block may be replaced via `patch_dictionary_block`. The block body must be constructed from the current file content, with the extra brace removed and the remaining syntax preserved.

## Forbidden Actions

- Do not replace the entire `system/fvSolution` file; modify only the SIMPLE block.
- Do not alter other blocks (solvers, relaxationFactors, etc.) unless they are also causing a parse error.

## MCP Tool Guidance

- `inspect_openfoam_dict`: retrieve the current SIMPLE block to see the exact syntax error.
- `patch_dictionary_block`: replace the SIMPLE block with the corrected block body.
- `validate_case_static`: verify that the parse error is resolved and no other fatal findings remain.

## Repair/Setup Plan Requirements

1. Read the current SIMPLE block with `inspect_openfoam_dict`.
2. Identify the extra opening brace – typically a line containing only `{` after the `SIMPLE` keyword.
3. Construct a corrected block body by removing that extra brace line while keeping all other entries (nNonOrthogonalCorrectors, pMinFactor, pMaxFactor, pRefCell, pRefValue, residualControl, etc.) exactly as they appear in the file.
4. Call `patch_dictionary_block` with `relative_path = "system/fvSolution"`, `block_name = "SIMPLE"`, and `block_body` set to the corrected body.
5. Run `validate_case_static` to confirm the fix.

## Validation Requirements

- `validate_case_static` must return no fatal findings related to dictionary parsing.
- The solver log on the next run must not contain `FOAM FATAL IO ERROR` or `Found { but expected }`.

## Evidence And Limits

- This skill is supported by evidence from a transonic turbulent rhoSimpleFoam case where a double brace in the SIMPLE block caused the parse error. The fix was to remove the extra brace and retain the intended block content.
- The skill does not prescribe a fixed block body; it relies on the existing file content to build the corrected block. This prevents overwriting custom SIMPLE settings.
- If the extra brace is not in the SIMPLE block but in another block, this skill is not applicable; a different targeted repair would be needed.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_extra_brace_in_fvsolution_simple_f397cd-4b05c9a6`

## Purpose
Fix a dictionary parse error in system/fvSolution caused by an extra opening brace in the SIMPLE block. This error prevents the solver from starting.

## Typical Symptoms
- Solver exits immediately with FOAM FATAL IO ERROR.
- Log line: 'Found { but expected }' in file system/fvSolution at line N.
- The error references the SIMPLE block.

## Diagnostic Checklist
1. Examine the solver log to confirm the error message and file location.
2. Use `inspect_openfoam_dict` to view the SIMPLE block in system/fvSolution.
3. Identify the extra opening brace; typically there is a `{` at the start of the block that should not be there.

## Relevant Files
- system/fvSolution

## Allowed Modification Scope
- Replace the SIMPLE block with a corrected version that removes the extra brace and preserves the intended entries.
- Use `patch_dictionary_block` to replace the block after constructing the corrected body.

## Forbidden Actions
- Do not replace other blocks or the entire file.
- Do not introduce unknown parameters.

## MCP Tool Guidance
- `inspect_openfoam_dict`: read the current SIMPLE block to see the malformed structure.
- `patch_dictionary_block`: replace the block with a corrected body. Ensure the body includes all necessary entries like nNonOrthogonalCorrectors, pMinFactor, pMaxFactor, pRefCell, pRefValue, and residualControl if present originally; otherwise, use a minimal valid block.
- `validate_case_static`: after repair, verify no further structural issues.

## Repair/Setup Plan Requirements
- The agent must construct the corrected block body by removing the extra brace and ensuring proper OpenFOAM dictionary syntax.
- If the original block content is unknown, use a minimal safe SIMPLE block (e.g., nNonOrthogonalCorrectors 0; pRefCell 0; pRefValue 1e5;).
- After repair, validate the case.

## Validation Requirements
- Static validation must pass.
- Solver should start without parse errors.

## Evidence And Limits
- This skill is based on a successful repair of an extra brace in the SIMPLE block for rhoSimpleFoam.
- It is limited to dictionary parse errors of the specific pattern 'Found { but expected }' in system/fvSolution SIMPLE.
- If the error is in a different block or file, this skill does not apply.

## Merged Candidate Evidence

Source proposal: `proposal-repair_dictionary_parse_error_17abdf-411739fa`

# Repair Dictionary Parse Error 17Abdf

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

Source proposal: `proposal-repair_dictionary_parse_error_3b8a78-bd274083`

# Repair Dictionary Parse Error 3B8A78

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
