## Purpose
This skill provides guidance for repairing a dictionary parse error in system/controlDict caused by a malformed functions block. The error is typically 'Found { but expected }' at a line within the functions block.

## Typical Symptoms
- Solver log shows `FOAM FATAL IO ERROR: Found { but expected }` in system/controlDict at line 49 or similar.
- The error occurs early during 'Create time' or before mesh initialization.

## Diagnostic Checklist
1. Use `read_openfoam_file` to read system/controlDict.
2. Use `inspect_openfoam_dict` to examine the 'functions' block.
3. Identify if the block has missing, extra, or mismatched braces.
4. Determine if the block contains any required function objects (e.g., probes, forces, writeObjects). If not, the block can be safely removed.

## Relevant Files
- system/controlDict (the file containing the parse error)

## Allowed Modification Scope
- The functions block can be replaced with an empty block using `patch_dictionary_block` with block_name='functions' and block_body=''.
- Alternatively, fix the brace syntax if the block is needed.

## Forbidden Actions
- Do not remove the functions block if it contains essential function objects.
- Do not edit other parts of controlDict without cause.

## MCP Tool Guidance
- Use `read_openfoam_file` and `inspect_openfoam_dict` to inspect the block.
- If removal is safe, use `patch_dictionary_block` with empty body.
- Always run `validate_case_static` after modification.

## Repair/Setup Plan Requirements
- Confirm the error is in the functions block.
- Check if the block is optional.
- If removal is chosen, proceed; otherwise, attempt to fix brace syntax.

## Validation Requirements
- `validate_case_static` must pass after repair.

## Evidence And Limits
- This skill is derived from a successful repair in case 2DCJ where the functions block had a syntax error. The block was emptied, and the case subsequently ran without issues.
- The repair is only valid when the functions block does not contain required function objects. If essential, the block must be fixed, not removed.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_controldict_functions_parse_error_stray_b_7c670e-8a902956`

## Purpose

Repair a malformed `functions` block in `system/controlDict` that contains only a stray brace pair (`{}`) causing a FOAM FATAL IO ERROR (`Found { but expected }`). The block is cleared entirely, restoring a valid controlDict.

## Typical Symptoms

- Solver log shows `FOAM FATAL IO ERROR` with message `Found { but expected }`
- Error location: `file: system/controlDict at line XX.` (line near the `functions` block)
- `inspect_openfoam_dict` reveals the `functions` block body is empty braces `{}` (or a single stray brace pair) instead of a valid dictionary or empty block.

## Diagnostic Checklist

1. Use `analyze_solver_log` to confirm the error signature: `dictionary_parse_error`, `FOAM FATAL IO ERROR`, `Found { but expected }`, `system/controlDict`.
2. Use `inspect_openfoam_dict` on `system/controlDict` to examine the `functions` block.
3. Verify the block body is a stray brace pair (`{}`) and contains no user-defined function objects.
4. Confirm no other parse errors exist in the file.

## Relevant Files

- `system/controlDict`

## Allowed Modification Scope

- Only the `functions` block of `system/controlDict` may be cleared using `patch_dictionary_block`.
- No other entries or blocks may be altered.

## Forbidden Actions

- Do not edit other blocks in `controlDict`.
- Do not add function objects.
- Do not touch any other case files.

## MCP Tool Guidance

- `patch_dictionary_block` with `block_name: "functions"` and `block_body: ""` to clear the block.
- `validate_case_static` after the edit to ensure the file is valid.

## Repair/Setup Plan Requirements

- The macro tool plan is safe to replay exactly as given, provided the preconditions are met.
- If the block contains any content beyond a stray brace pair, do not apply; instead fall back to guidance.

## Validation Requirements

- `validate_case_static` must succeed.
- The solver must start without a parse error.

## Evidence And Limits

- This skill is derived from a successful repair on a 2D mixing layer case (simpleFoam, incompressible, turbulent RANS).
- It is only applicable when the parse error is definitively caused by an empty stray brace pair in the `functions` block.
- If the block contains any user-defined function objects, the repair would destroy them; never apply in that case.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_controldict_functions_parse_error_remove__042724-23aabea6`

# repair_controldict_functions_parse_error_remove_block

## Purpose
Resolve a FOAM FATAL IO ERROR in system/controlDict caused by a malformed functions block (missing include, extra brace, etc.) by removing the entire functions block. This allows the solver to proceed when the functions block is not required for the simulation.

## Typical Symptoms
- Solver exits with `FOAM FATAL IO ERROR`.
- Error message contains `Found { but expected }`.
- Error location points to `system/controlDict at line 49.` (or a nearby line within the `functions` block).
- The `functions` block may contain a `#include` directive that is missing, or an unbalanced brace.

## Diagnostic Checklist
1. Inspect the solver log using `analyze_solver_log` to confirm the error signature: `error_type: dictionary_parse_error`, file `system/controlDict`, message `Found { but expected }`.
2. Use `inspect_openfoam_dict` on `system/controlDict` to view the `functions` block. Look for missing `#include` files or extra `{`/`}` characters.
3. Check if the `functions` block contains any function objects that are essential for the user's case (e.g., probes, forces, fieldAverage). If essential, do not apply this skill; instead fix the specific syntax error. If the block is empty or contains only a problematic include, removal is safe.
4. Run `validate_case_static` to ensure no other critical issues exist.

## Relevant Files
- `system/controlDict` (the functions block inside it)
- `system/controlDict.bak` (backup created by the repair tool)

## Allowed Modification Scope
- Only the `functions` block in `system/controlDict` may be replaced with an empty string.
- No other dictionary entries, files, or field data may be altered.

## Forbidden Actions
- Do not remove the `functions` block if it contains correctly formatted function objects that are required by the simulation.
- Do not modify any other block in `system/controlDict`.
- Do not edit `0/` field files, `constant/` files, or `system/fvSchemes`, `system/fvSolution`.

## MCP Tool Guidance
- Use `patch_dictionary_block` with `relative_path="system/controlDict"`, `block_name="functions"`, and `block_body=""` to remove the block.
- Always run `validate_case_static` before and after the repair to check for side effects.
- Use `analyze_solver_log` to verify the error signature before applying the skill.

## Repair/Setup Plan Requirements
1. Validate the case with `validate_case_static`.
2. Apply `patch_dictionary_block` to replace the `functions` block with an empty string.
3. Validate again with `validate_case_static`.

## Validation Requirements
- The repair is successful if `validate_case_static` returns no new errors and a subsequent solver run does not produce the same parse error.
- If the solver still fails, further investigation is needed (e.g., check if the `functions` block was essential).

## Evidence And Limits
- This skill is applicable only when the parse error is confirmed to be in the `functions` block of `system/controlDict` due to a missing include or extra brace.
- It is a conservative fix; it removes the entire block, which may delete user-defined function objects. Use only when the block is non-essential or empty.
- The skill was derived from a successful repair of a simpleFoam case where the `functions` block contained a problematic `#include` directive. It may apply to any solver that reads `system/controlDict`.
- If the `functions` block is required, the user should manually fix the syntax error (e.g., provide the missing include file) instead of using this skill.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_controldict_functions_parse_error_69cc7a-f9935953`

# Skill: Repair Malformed functions Block in system/controlDict

## Purpose
Fix a dictionary parse error in system/controlDict caused by a malformed functions block, typically containing stray braces or invalid syntax. This skill replaces the entire functions block with an empty string to allow the solver to proceed, at the cost of disabling any function objects.

## Typical Symptoms
- Solver log shows `FOAM FATAL IO ERROR`
- Error message: `Found { but expected }` or similar parse error
- Error location: `system/controlDict at line X`
- The error persists after basic syntax checks

## Diagnostic Checklist
- [ ] Use `analyze_solver_log` to confirm error type and location.
- [ ] Inspect `system/controlDict` with `inspect_openfoam_dict` or `read_openfoam_file` to locate the malformed functions block.
- [ ] Verify that the functions block is the source of the parse error (e.g., stray braces, missing closing braces).

## Relevant Files
- `system/controlDict`

## Allowed Modification Scope
- Replace the `functions` block with an empty string. No other modifications are permitted.

## Forbidden Actions
- Do not edit other blocks or entries in controlDict without explicit evidence.
- Do not attempt to manually fix the functions block content; a full removal is safer and simpler.

## MCP Tool Guidance
- `validate_case_static`: run before and after the repair.
- `patch_dictionary_block`: provides an atomic replacement of the functions block.

## Repair/Setup Plan Requirements
1. Execute `validate_case_static` to get a baseline.
2. Use `patch_dictionary_block` with `block_name: functions` and `block_body: ""`.
3. Execute `validate_case_static` again to confirm the error is gone.

## Validation Requirements
- Static validation must pass.
- A subsequent solver attempt should not encounter the same parse error.

## Evidence And Limits
- This skill is based on a successful repair where a stray brace pair `{}` inside the functions block caused a parse error. Removing the block resolved it.
- It is a destructive fix: all function objects (e.g., probes, residuals) are removed. Inform the user if function objects were present.
- Only apply when the error signature exactly matches the described pattern.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_clear_controldict_functions_stray_brace_0d35e1-385e9642`

## Purpose

Fix a dictionary parse error in system/controlDict where the functions block contains a stray brace pair causing "Found { but expected }" error.

## Typical Symptoms

- FOAM FATAL IO ERROR with message "Found { but expected }" in system/controlDict at a line within the functions block.
- The solver fails immediately before creating the mesh.

## Diagnostic Checklist

1. Use analyze_solver_log to confirm the error type and exact location (system/controlDict, line referencing functions block).
2. Use inspect_openfoam_dict on system/controlDict to examine the content of the functions block.
3. Verify that the block is empty or contains only a stray brace pair (e.g., `functions { { } }` or similar).
4. If the block is empty or contains only stray braces, proceed with clearing; otherwise, consider local repair of the brace syntax.

## Relevant Files

- system/controlDict

## Allowed Modification Scope

- Clear the entire functions block using patch_dictionary_block with block_body "" (empty string), effectively removing the block.

## Forbidden Actions

- Do not clear the functions block if it contains essential function objects (probes, sampling, etc.).
- Do not modify other blocks in system/controlDict.

## MCP Tool Guidance

- Use `inspect_openfoam_dict` to read the block content.
- Use `patch_dictionary_block` with block_name "functions" and block_body "" to clear the block.
- Use `validate_case_static` after modification.

## Repair/Setup Plan Requirements

- Only execute the clearing if the diagnostic confirms that the block contains no functional content beyond the stray brace.

## Validation Requirements

- Run validate_case_static; no errors should appear.
- Run the solver; it should proceed past the dictionary parsing stage.

## Evidence And Limits

- This repair is supported by a successful trace where clearing the functions block resolved the error in a simpleFoam case.
- It is not safe for cases that rely on function objects defined in the functions block; in such cases, a local removal of the stray brace pair is required instead.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_controldict_functions_stray_brace_648790-92c51371`

## Purpose
Resolve a dictionary parse error in system/controlDict caused by a stray brace pair inside the `functions` block, which causes OpenFOAM to emit "Found { but expected }" and fail to start the solver.

## Typical Symptoms
The solver log shows `FOAM FATAL IO ERROR: Found { but expected }` with the file `system/controlDict at line 49.` (or near the functions block). The solver does not execute.

## Diagnostic Checklist
- Read the system/controlDict file using `read_openfoam_file` or inspect with `inspect_openfoam_dict`.
- Identify the `functions` block and confirm it contains an unmatched `{` (e.g., empty braces `{}` or a stray brace) that triggers the parse error.
- Verify that no other dictionary entries are broken.

## Relevant Files
system/controlDict

## Allowed Modification Scope
The `functions` block may be replaced with an empty block (i.e., `functions {}`) or simply emptied to remove the stray brace. In this skill, the block is emptied entirely, which removes all function objects. The user may later re-add function objects as needed.

## Forbidden Actions
Do not delete or modify other blocks in controlDict. Do not attempt to manually fix brace matching without clear evidence of the exact malformation; the safe repair is to empty the block.

## MCP Tool Guidance
Use `patch_dictionary_block` with `block_name: "functions"` and `block_body: ""` to empty the block. Then run `validate_case_static` to confirm the case is free of static errors.

## Repair/Setup Plan Requirements
1. Confirm the error is `dictionary_parse_error` with `Found { but expected }` in system/controlDict.
2. Empty the `functions` block via `patch_dictionary_block`.
3. Run `validate_case_static` and ensure no fatal findings remain.

## Validation Requirements
Successful static validation; solver should start without parse errors.

## Evidence And Limits
This skill is derived from a successful repair where a stray brace pair in the `functions` block caused a parse error. It is safe when the error signature matches exactly. If the error persists after emptying the block, the issue may lie elsewhere; do not retry. The skill does not restore any function objects; the user is responsible for re-adding them.

## Merged Candidate Evidence

Source proposal: `proposal-repair_dictionary_parse_error_284f40-1dff9deb`

# Repair Dictionary Parse Error 284F40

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

Source proposal: `proposal-repair_dictionary_parse_error_ba00a5-6e668972`

# Repair Dictionary Parse Error Ba00A5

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
